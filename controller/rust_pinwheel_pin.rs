// SPDX-License-Identifier: GPL-2.0

//! pinwheel-pin: a misc device exposing cheap, per-range page pinning.
//!
//! Motivation (pinwheel-llm thesis, the watcher study and the hardware evaluation): `mlock()`/`munlock()` both
//! modify a process's VMA tree, so both require the whole-process
//! `mm->mmap_lock`, which is also needed by that process's own page faults.
//! A sliding window that locks/unlocks tensor ranges every token pays that
//! whole-process stall on every call, measured directly to cost more than
//! the eviction guarantee it buys once the window covers more than a small,
//! mostly-static tail (research-log.md, 2026-10-31).
//!
//! `pin_user_pages_fast()` (GUP-fast) instead bumps a refcount on the
//! individual page itself and, for already-resident pages, does not take
//! `mm->mmap_lock` at all. The kernel's own reclaim path already skips
//! pages pinned this way. `io_uring`'s existing buffer registration reaches
//! this same primitive, but hardcodes `FOLL_WRITE`, which forces a
//! copy-on-write materialization on a `MAP_PRIVATE` file mapping even when
//! the caller never writes a byte, confirmed directly via `/proc/self/smaps`
//! (Private_Clean -> Private_Dirty + Anonymous on registration). That
//! defeats the purpose: it protects a private copy, not the original,
//! shared, file-backed page a separate read-only mapping (such as
//! llama.cpp's own model mapping) depends on.
//!
//! This device calls `pin_user_pages_fast()` directly, without `FOLL_WRITE`,
//! so it pins the real page any other mapping of the same file region
//! already shares, with no copy and no lock contention for the common case.

// Two Rust-for-Linux APIs are supported from one source file. The default is the
// newer one (the QEMU dev tree). `--cfg pinwheel_old_misc` is the 7.0.0 tree the
// real machine's kernel is built from (controller/r0-build/Kbuild sets it).
#![allow(unexpected_cfgs)]

use kernel::ffi::{c_ulong, c_void};
use core::sync::atomic::{AtomicPtr, AtomicUsize, Ordering};
use kernel::{
    bindings,
    device::Device,
    fs::File,
    ioctl::{_IOR, _IOW},
    miscdevice::{MiscDevice, MiscDeviceOptions, MiscDeviceRegistration},
    mm::virt::VmaNew,
    new_mutex,
    page::{Page, PAGE_SIZE},
    prelude::*,
    sync::{aref::ARef, Arc, Mutex},
    types::Opaque,
    transmute::{AsBytes, FromBytes},
    uaccess::{UserPtr, UserSlice},
};

/// "Quota exceeded", spelled so that both kernel trees accept it.
fn edquot() -> Error {
    Error::from_errno(-(bindings::EDQUOT as i32))
}

/// One `{ address, length }` pair, passed from userspace for both PIN and
/// UNPIN. `len` is rounded up to whole pages by the caller's choice of
/// `uaddr`/`len`; this device does not re-align it.
#[repr(C)]
#[derive(Clone, Copy)]
struct PinRange {
    uaddr: u64,
    len: u64,
}

// SAFETY: `PinRange` is a plain pair of `u64`s. Every bit pattern is a
// valid value, there is no padding to leak and no invariant to uphold.
unsafe impl FromBytes for PinRange {}

const PINWHEEL_PIN: u32 = _IOW::<PinRange>('P' as u32, 1);
const PINWHEEL_UNPIN: u32 = _IOW::<PinRange>('P' as u32, 2);

/// Name a byte range as one unit (a dense model's one kept set, or
/// one MoE expert's three tensor slices), reusing the tensor/expert data
/// controller/make_pin_list.py and expert_map_olmoe.csv already compute.
/// REGISTER_GROUP records the range under a group_id and hands back a slot
/// in the probability channel. A later PIN whose address is exactly a
/// registered group's start address becomes a group-bound pin: those,
/// and only those, are what the memory-pressure shrinker may hand back,
/// lowest probability first.
#[repr(C)]
#[derive(Clone, Copy)]
struct GroupRange {
    group_id: u64,
    uaddr: u64,
    len: u64,
}

// SAFETY: `GroupRange` is a plain triple of `u64`s, same reasoning as `PinRange` above.
unsafe impl FromBytes for GroupRange {}

const PINWHEEL_REGISTER_GROUP: u32 = _IOW::<GroupRange>('P' as u32, 3);
/// Only `group_id` is read for this one; `uaddr`/`len` are ignored.
const PINWHEEL_UNREGISTER_GROUP: u32 = _IOW::<GroupRange>('P' as u32, 4);

/// include/linux/mm_types.h (this tree, verified directly, not assumed):
/// `FOLL_LONGTERM = 1 << 8`. Deliberately not `FOLL_WRITE` (`1 << 0`): that
/// is the flag that forces the copy-on-write this device exists to avoid.
const FOLL_LONGTERM: u32 = 1 << 8;

/// A page cap per open file, the `RLIMIT_MEMLOCK`-equivalent placeholder
/// for this device: an unprivileged caller should not be able to pin an
/// unbounded amount of memory through it. 256 MiB at 4 KiB pages.
const MAX_PINNED_PAGES: usize = (256 * 1024 * 1024) / 4096;

/// A SEPARATE, device-wide cap across every open file descriptor, not just
/// one. Without this, the per-file cap above is not a real limit at all: a
/// caller can open the device as many times as it likes, each stays safely
/// under 256 MiB, and the total is unbounded. Confirmed directly, not
/// assumed: 20 fds at 64 MiB each (all comfortably under the per-file cap)
/// reached 1,280 MiB pinned and unreclaimable in a 2 GiB QEMU guest before
/// this cap existed (docs/research-log.md, 2026-12-01). 1 GiB here, 4 times
/// the per-file cap, enough for several real, legitimate concurrent
/// `--pin-ahead-mib` windows, not enough to starve the machine.
const MAX_TOTAL_PINNED_PAGES: usize = (1024 * 1024 * 1024) / 4096;

/// Feedback: which of this file's group-bound pins has the shrinker
/// released since the last call. Without it userspace cannot tell, and a
/// controller that re-pins a group the kernel just gave back (which may read
/// it from disk again) would fight the shrinker. One bit per probability-channel
/// slot, cleared by the call. The return value is how many bits were set.
#[repr(C)]
#[derive(Clone, Copy)]
struct ReleasedMap {
    bits: [u64; MAX_GROUPS / 64],
}

// SAFETY: a plain array of `u64`, no padding, every bit pattern valid.
unsafe impl AsBytes for ReleasedMap {}

/// Sets how the memory-pressure shrinker counts what it holds, device-wide:
/// 0 = groups (default), 1 = pages. A u64, passed by pointer.
const PINWHEEL_VALVE: u32 = _IOW::<u64>('P' as u32, 6);
const VALVE_GROUPS: usize = 0;
const VALVE_PAGES: usize = 1;
const PINWHEEL_RELEASED: u32 = _IOR::<ReleasedMap>('P' as u32, 5);

/// `SHRINKER_MEMCG_AWARE`, `BIT(3)` in include/linux/shrinker.h (checked
/// directly in this tree). A `BIT()` macro, so bindgen does not export it.
const SHRINKER_MEMCG_AWARE: u32 = 1 << 3;
/// `SHRINKER_NONSLAB`, `BIT(4)`. Tells the cgroup reclaim path this shrinker
/// does not free slab objects, so it must still be called even when kernel
/// memory accounting is off (mm/shrinker.c skips it otherwise). Ours frees
/// pinned user pages, not slab.
const SHRINKER_NONSLAB: u32 = 1 << 4;
/// `SLAB_ACCOUNT`: objects are charged to the allocating task's cgroup. The
/// kernel only defines this flag when it is built with cgroup memory support
/// (`CONFIG_MEMCG`), and defines it as 0 otherwise, so mirror that: this
/// module must build and work on a kernel without cgroups too (the shrinker
/// then simply acts as an ordinary global one).
#[cfg(CONFIG_MEMCG)]
const SLAB_ACCOUNT: u32 = 1 << bindings::_slab_flag_bits__SLAB_ACCOUNT;
#[cfg(not(CONFIG_MEMCG))]
const SLAB_ACCOUNT: u32 = 0;

/// How many distinct groups can be registered device-wide at once. Without
/// a count cap, registering a 1-byte range per call lets a caller exhaust
/// kernel memory with unboundedly many table entries, no matter how small
/// each one's own byte length is, a cheap, different exhaustion than the
/// byte-budget one below. The same class of gap `MAX_TOTAL_PINNED_PAGES`
/// closed above, designed in from the start here instead of found after
/// the fact (docs/research-log.md, 2026-12-01). 4096 is comfortably above
/// OLMoE's own 1,024 (layer, expert) pairs with room for more than one
/// model's worth of groups at once.
const MAX_GROUPS: usize = 4096;

/// Total bytes nameable across every registered group, device-wide. This
/// bounds the registration table itself, not actual memory use: a group
/// is only ever pinned later through pin()'s own, separately capped call,
/// so this can be generous. 16 GiB is comfortably above any one model
/// this project uses.
const MAX_GROUP_BYTES: usize = 16 * 1024 * 1024 * 1024;

/// The probability channel, the plan's own "shared-memory ring
/// buffer, no syscall per update" (thesis-master-plan.md 5.4). One 8-byte
/// slot per registered group, indexed by the slot number
/// register_group() returns, mmap()ed read-write and shared by every
/// process that opens this device, the same physical pages regardless of
/// which open file's mmap() call inserted them.
///
/// A slot packs `(probability << PROB_DEADLINE_BITS) | deadline_ns`, with
/// deadline truncated to 48 bits (about 78 hours of nanosecond-resolution
/// monotonic time, far past any realistic "a few tokens from now"
/// deadline this project uses). Comparing the whole u64 numerically
/// compares probability first, deadline second, so a plain atomic
/// compare-and-swap loop from userspace, no kernel call at all, already
/// IS the max-merge rule several concurrent writers need: "protect if any
/// active consumer needs it soon", never a last-write-wins overwrite. The kernel's whole job here is handing out the shared
/// page, not policing the merge, same division of labor as io_uring's own
/// SQ/CQ rings.
// The kernel now reads a slot (the shrinker ranks groups by it), and
// this is still the one place the wire format is defined.
const PROB_DEADLINE_BITS: u32 = 48;
#[allow(dead_code)]
const PROB_DEADLINE_MASK: u64 = (1u64 << PROB_DEADLINE_BITS) - 1;
const PROB_SLOT_BYTES: usize = 8;
const PROB_SLOTS_PER_PAGE: usize = PAGE_SIZE / PROB_SLOT_BYTES;
/// One slot per possible group, so a registration's slot index is always valid.
const PROB_PAGES: usize = MAX_GROUPS.div_ceil(PROB_SLOTS_PER_PAGE);

// `bindings::page`'s real layout is a union-heavy, config-dependent struct not meant
// to be read from Rust; we only ever pass its address through to these two kernel
// functions and back, never read a field of it ourselves, so the FFI-safety lint's
// complaint about its internals (it trips on a zero-field `lockdep_map` when
// CONFIG_LOCKDEP is off) does not apply to how this module actually uses the type.
#[allow(improper_ctypes)]
unsafe extern "C" {
    fn pin_user_pages_fast(
        start: u64,
        nr_pages: i32,
        gup_flags: u32,
        pages: *mut *mut bindings::page,
    ) -> i32;
    fn unpin_user_pages(pages: *mut *mut bindings::page, npages: u64);
    /// Exported kernel symbol: does the calling task hold this capability in the
    /// initial user namespace? Used only for the two access checks below.
    fn capable(cap: i32) -> bool;
}

/// `CAP_SYS_ADMIN`, from include/uapi/linux/capability.h.
const CAP_SYS_ADMIN: i32 = 21;

/// Registrant value of a group whose registering file has been closed.
const NO_REGISTRANT: usize = 0;

/// One successfully pinned range, tracked so it can be released on an
/// explicit UNPIN or, if the caller never gets to call that, when the
/// device file itself is closed (crash-safety: a pin never outlives the
/// fd that requested it).
struct PinnedEntry {
    uaddr: u64,
    pages: KVVec<*mut bindings::page>,
    /// Group-bound pins only: this pin's node in the kernel's per-cgroup
    /// list (see `LruItem`). `None` for a plain pin, which the shrinker
    /// never sees.
    lru_item: Option<LruItemPtr>,
}

/// The kernel only calls a shrinker for a cgroup's own memory limit (every
/// speed experiment in this project uses one) if the shrinker is
/// cgroup-aware, and the kernel decides WHICH cgroup an object belongs to
/// from where it was allocated. So each group-bound pin gets one of these,
/// allocated with `GFP_KERNEL_ACCOUNT` in the pinning task's own context
/// (charged to that task's cgroup, no cgroup API needed), and linked into a
/// cgroup-aware `list_lru`. The list is used for exactly two things: telling
/// the kernel "this cgroup has something releasable" so it calls the
/// shrinker, and counting. The ORDER of release is still decided by
/// probability, never by this list's own order.
///
/// `repr(C)` with `node` first: the walk callback gets a `*mut list_head`
/// and casts it back to the whole item.
#[repr(C)]
struct LruItem {
    node: bindings::list_head,
    /// The owning group's probability-channel slot, unique among live groups.
    slot: usize,
}

/// An `LruItem` living in `Shared::item_cache` (not a `KBox`: it must come
/// from a slab cache, see `Shared::item_cache`). Freed only by
/// `Shared::release_group_pins`, after it has been taken off the list.
struct LruItemPtr(core::ptr::NonNull<LruItem>);

// SAFETY: the pointee's raw list pointers are only touched by the kernel's
// list_lru code under its own lock, and the allocation is only freed once,
// by whoever holds this (single owner) wrapper.
unsafe impl Send for LruItemPtr {}
// SAFETY: as above.
unsafe impl Sync for LruItemPtr {}

// SAFETY: the raw `*mut bindings::page` entries are never dereferenced by
// this module, only handed back to `unpin_user_pages()`. All access to a
// `PinnedEntry` goes through this device's own `Mutex`, which is what
// actually makes it safe to move between threads.
unsafe impl Send for PinnedEntry {}
// SAFETY: see the `Send` impl above; the same reasoning applies to sharing
// a `&PinnedEntry` across threads, since nothing reads through the raw
// pointers without going through the kernel's own pinning API.
unsafe impl Sync for PinnedEntry {}

/// One registered group: a name for a byte range, nothing pinned yet.
struct GroupEntry {
    group_id: u64,
    uaddr: u64,
    len: u64,
    /// This group's probability-channel slot (see `PROB_DEADLINE_BITS`'s own
    /// comment). Assigned once at registration and never reused while this
    /// entry is live, independent of this entry's own position in
    /// `GroupTable::entries`, which shifts as other groups are added and
    /// removed. Getting this wrong (reusing "position in the list" as the
    /// slot number) would silently hand two different groups the same
    /// slot after an unrelated, earlier unregistration, caught and fixed
    /// before it ever shipped, not after.
    slot: usize,
    /// The pages pinned on this group's behalf, if any. Kept HERE, in
    /// the device-wide table, instead of in the pinning file's own `Inner`
    /// like an ungrouped pin, for one reason: the memory-pressure shrinker
    /// below has to be able to find and release them without knowing which
    /// open file made the pin.
    pinned: Option<PinnedEntry>,
    /// Which open file pinned this group (`RustPinwheelPinFile::owner`), so
    /// only that file can UNPIN it, and closing that file releases it.
    owner: usize,
    /// Which open file registered this group (`RustPinwheelPinFile::owner`). Only that
    /// file, or a task with CAP_SYS_ADMIN, can unregister it. When that file closes the
    /// group stays (it names structure that outlives one controller process) and this
    /// becomes `NO_REGISTRANT`, which any opener may unregister. See
    /// docs/security-threat-model.md, finding 1.
    registrant: usize,
    /// Set when the memory-pressure shrinker released this group's pin, read
    /// and cleared by the owner's `PINWHEEL_RELEASED` call, cleared too by any
    /// re-pin or explicit unpin.
    released: bool,
}

/// Device-wide, shared by every open file, unlike `Inner`'s pinned ranges.
/// A group names structure that outlives any one controller process (an
/// expert's file offset does not change because the process that told the
/// kernel about it exited), so its lifetime is not tied to any one fd the
/// way a pin is. Each group records the open file that registered it and only that
/// file (or CAP_SYS_ADMIN) can unregister it, so one client cannot remove another
/// client's groups. Still shared by every opener: the probability channel and the
/// device-wide 1 GiB pin cap. See docs/security-threat-model.md.
struct GroupTable {
    entries: KVVec<GroupEntry>,
    total_bytes: usize,
    /// Slot numbers freed by past unregistrations, reused before anything
    /// past `next_new_slot` is ever handed out.
    free_slots: KVVec<usize>,
    /// The next never-before-used slot, only handed out once `free_slots`
    /// is empty. Bounded by `MAX_GROUPS`, the probability channel's real,
    /// fixed size.
    next_new_slot: usize,
}

/// Allocates and zeroes the probability channel's backing pages once, at
/// module load. A plain function call so it can sit inside a
/// try_pin_init! field expression as one expression (see that macro's own
/// comment elsewhere in this file for why `?` only works there).
fn alloc_prob_pages() -> Result<KVVec<Page>> {
    let mut pages: KVVec<Page> = KVVec::with_capacity(PROB_PAGES, GFP_KERNEL)?;
    for _ in 0..PROB_PAGES {
        pages.push(Page::alloc_page(GFP_KERNEL | __GFP_ZERO)?, GFP_KERNEL)?;
    }
    Ok(pages)
}

/// Everything this device shares across every open file, in one allocation,
/// so the memory-pressure shrinker can reach all of it through a
/// single pointer.
#[pin_data(PinnedDrop)]
struct Shared {
    /// Device-wide pinned page count (the `MAX_TOTAL_PINNED_PAGES` cap).
    total_pages: AtomicUsize,
    /// How the shrinker counts its objects (`PINWHEEL_VALVE`): `VALVE_GROUPS`
    /// or `VALVE_PAGES`. See `pin_shrink_count`.
    valve_unit: AtomicUsize,
    /// Pages held by group-bound pins, and how many such pins there are, so
    /// that a count of list items can be turned into a count of pages.
    grouped_pages: AtomicUsize,
    grouped_pins: AtomicUsize,
    /// `VALVE_PAGES` only: pages the kernel has asked for that were not yet
    /// enough to pay for a whole group.
    debt: AtomicUsize,
    /// The cgroup-aware list of group-bound pins (see `LruItem`).
    lru: Opaque<bindings::list_lru>,
    /// Where `LruItem`s come from. It has to be a slab cache created with
    /// `SLAB_ACCOUNT`, allocated through `kmem_cache_alloc_lru`, because that
    /// is the one path that also creates the allocating cgroup's own sublist
    /// in `lru` (nothing a module can call does that separately). A plain
    /// accounted `kmalloc` was tried first and silently put every item on
    /// the root cgroup's list, so the kernel never asked this shrinker for
    /// anything when a cgroup limit was what ran out (measured, see
    /// research-log.md).
    item_cache: AtomicPtr<bindings::kmem_cache>,
    /// Hands each open file its `owner` id.
    next_owner: AtomicUsize,
    #[pin]
    groups: Mutex<GroupTable>,
    /// The probability channel's backing pages, allocated once here and
    /// shared read-write into every process that mmap()s this device
    /// (same physical memory each time, not a private copy per mapping).
    prob_pages: KVVec<Page>,
    /// The registered shrinker, freed in `Shared`'s own drop before any
    /// other field goes away.
    shrinker: AtomicPtr<bindings::shrinker>,
}

// SAFETY: the only fields without an automatic `Send` are the kernel's
// `list_lru` and the shrinker pointer. A `list_lru` is built for concurrent
// use from any thread (it takes its own spinlocks internally, which is why
// reclaim can call into it from any CPU), and the shrinker pointer is only
// written once, before the shrinker is registered, and freed once, in drop.
unsafe impl Send for Shared {}
// SAFETY: see the `Send` impl above, the same reasoning covers `&Shared`.
unsafe impl Sync for Shared {}

fn new_shared() -> Result<Arc<Shared>> {
    let shared = Arc::try_pin_init(
        try_pin_init!(Shared {
            total_pages: AtomicUsize::new(0),
            valve_unit: AtomicUsize::new(VALVE_GROUPS),
            grouped_pages: AtomicUsize::new(0),
            grouped_pins: AtomicUsize::new(0),
            debt: AtomicUsize::new(0),
            lru: Opaque::zeroed(),
            item_cache: AtomicPtr::new(core::ptr::null_mut()),
            next_owner: AtomicUsize::new(1),
            groups <- new_mutex!(GroupTable {
                entries: KVVec::new(),
                total_bytes: 0,
                free_slots: KVVec::new(),
                next_new_slot: 0,
            }),
            prob_pages: alloc_prob_pages()?,
            shrinker: AtomicPtr::new(core::ptr::null_mut()),
        }? Error),
        GFP_KERNEL,
    )?;
    register_shrinker(&shared)?;
    Ok(shared)
}

/// Hooks this device into the kernel's own memory-pressure path.
///
/// What this is and is not. A shrinker is the kernel's standard "memory is
/// short, give some back" callback. It cannot reorder or evict the page
/// cache itself (that stays the kernel's own LRU's job, untouched). What it
/// CAN do, and what this one does, is release this device's own pins: a
/// pinned page is exactly a page reclaim must skip, so under pressure the
/// device hands back whole GROUPS, lowest probability first (read straight
/// out of the shared probability channel), and from then on those pages are
/// ordinary, evictable page cache again. Before this, a pin was held until
/// userspace let go or exited, however short memory got.
///
/// Only group-bound pins are ever released. A plain, ungrouped pin is never
/// touched by this, so a caller that does not use groups sees no change
/// (own safety property, tested directly, not assumed).
fn register_shrinker(shared: &Arc<Shared>) -> Result {
    let mut args = bindings::kmem_cache_args::default();
    // SAFETY: valid NUL-terminated name, `args` is zeroed (all defaults), the
    // size is that of the type allocated from it.
    let cache = unsafe {
        bindings::__kmem_cache_create_args(
            c"pinwheel_pin_item".as_char_ptr(),
            core::mem::size_of::<LruItem>() as u32,
            &raw mut args,
            SLAB_ACCOUNT,
        )
    };
    if cache.is_null() {
        return Err(ENOMEM);
    }
    shared.item_cache.store(cache, Ordering::Release);
    // SAFETY: the name is a valid, NUL-terminated C string with no `%` in it.
    let sh = unsafe { bindings::shrinker_alloc(SHRINKER_MEMCG_AWARE | SHRINKER_NONSLAB, c"pinwheel-pin".as_char_ptr()) };
    if sh.is_null() {
        // SAFETY: no object was ever allocated from it.
        unsafe { bindings::kmem_cache_destroy(cache) };
        shared.item_cache.store(core::ptr::null_mut(), Ordering::Release);
        return Err(ENOMEM);
    }
    // SAFETY: `shared.lru` is zeroed, never used yet, at a stable address (inside
    // the pinned `Arc`), and `sh` is a freshly allocated, not-yet-registered
    // shrinker, which is the order `list_lru_init_memcg()` itself requires.
    let ret = unsafe { bindings::__list_lru_init(shared.lru.get(), true, sh) };
    if ret != 0 {
        // SAFETY: never registered, so freeing it directly is correct. Nothing
        // was allocated from the cache either.
        unsafe {
            bindings::shrinker_free(sh);
            bindings::kmem_cache_destroy(cache);
        }
        shared.item_cache.store(core::ptr::null_mut(), Ordering::Release);
        return Err(Error::from_errno(ret));
    }
    // SAFETY: `sh` is not yet visible to the kernel, so these writes cannot race
    // anything. `private_data` borrows (does not count) the `Arc<Shared>`:
    // `Shared`'s own drop calls `shrinker_free()`, which waits out any in-flight
    // callback, strictly before the allocation behind this pointer can be freed.
    unsafe {
        (&raw mut (*sh).count_objects).write(Some(pin_shrink_count));
        (&raw mut (*sh).scan_objects).write(Some(pin_shrink_scan));
        // One object is a whole group (hundreds to thousands of pages), so the
        // default batch of 128 objects would mean the shrinker is almost never
        // asked. One at a time instead.
        (&raw mut (*sh).batch).write(1);
        (&raw mut (*sh).private_data).write(Arc::as_ptr(shared).cast_mut().cast::<c_void>());
        bindings::shrinker_register(sh);
    }
    shared.shrinker.store(sh, Ordering::Release);
    Ok(())
}

impl Shared {
    /// Reads one group's current probability-channel slot. The kernel only
    /// ever uses this value to RANK groups against each other, never for
    /// anything memory-safety-relevant. A userspace writer can update a slot
    /// while this read is in flight, which Rust's own rules call a data race
    /// (the safe-looking `Page` API in this tree offers no relaxed-atomic
    /// read). The worst case is one torn value ranking one group wrongly
    /// once. Known and accepted, the same trade the C kernel makes with
    /// `READ_ONCE()` on a ring userspace also writes, flagged for the
    /// upstream `Page` API to grow a proper atomic read.
    fn read_slot(&self, slot: usize) -> u64 {
        let mut buf = [0u8; 8];
        if let Some(page) = self.prob_pages.get(slot / PROB_SLOTS_PER_PAGE) {
            // SAFETY: `buf` is valid for 8 bytes of writes, the offset is in
            // bounds. Race with userspace: see the doc comment above.
            let _ = unsafe {
                page.read_raw(buf.as_mut_ptr(), (slot % PROB_SLOTS_PER_PAGE) * PROB_SLOT_BYTES, PROB_SLOT_BYTES)
            };
        }
        u64::from_ne_bytes(buf)
    }

    /// Zeroes one group's slot, so a group that later reuses the slot does
    /// not inherit the previous occupant's last claim (the gap left
    /// open, now closable since the page API gives a real mapped write).
    fn clear_slot(&self, slot: usize) {
        if let Some(page) = self.prob_pages.get(slot / PROB_SLOTS_PER_PAGE) {
            // SAFETY: offset and length in bounds. A concurrent userspace
            // claim racing this write is harmless for the same reason as above.
            let _ = unsafe { page.fill_zero_raw((slot % PROB_SLOTS_PER_PAGE) * PROB_SLOT_BYTES, PROB_SLOT_BYTES) };
        }
    }

    /// Releases a group's pins (if any) and fixes both counters. Returns the
    /// pages released. The caller holds the group-table lock.
    fn release_group_pins(&self, entry: &mut GroupEntry) -> usize {
        let Some(mut p) = entry.pinned.take() else {
            return 0;
        };
        let n = p.pages.len();
        if let Some(item) = p.lru_item.take() {
            // SAFETY: the item was added to this same list in `pin_grouped_reserved`
            // and is freed exactly once, here, straight after leaving it.
            unsafe {
                bindings::list_lru_del_obj(self.lru.get(), &raw mut (*item.0.as_ptr()).node);
                bindings::kmem_cache_free(self.item_cache.load(Ordering::Acquire), item.0.as_ptr().cast());
            }
        }
        // SAFETY: exactly the pages this entry pinned, taken out of the entry
        // just above so no second release of them can happen.
        unsafe { unpin_user_pages(p.pages.as_mut_ptr(), n as u64) };
        self.total_pages.fetch_sub(n, Ordering::AcqRel);
        self.grouped_pages.fetch_sub(n, Ordering::AcqRel);
        self.grouped_pins.fetch_sub(1, Ordering::AcqRel);
        n
    }

    /// Average size of a group-bound pin, in pages (at least 1).
    fn pages_per_group_pin(&self) -> usize {
        let pins = self.grouped_pins.load(Ordering::Acquire);
        if pins == 0 {
            return 1;
        }
        (self.grouped_pages.load(Ordering::Acquire) / pins).max(1)
    }

    /// `PINWHEEL_VALVE`: choose how the shrinker counts.
    fn set_valve(&self, unit: u64) -> Result {
        let (unit, batch) = match unit {
            // One object is one group, offered one at a time.
            0 => (VALVE_GROUPS, 1),
            // Objects are pages. The kernel only calls once it wants at least
            // `batch` of them, so keep that far below a normal pass's request.
            1 => (VALVE_PAGES, 16),
            _ => return Err(EINVAL),
        };
        let sh = self.shrinker.load(Ordering::Acquire);
        if sh.is_null() {
            return Err(ENODEV);
        }
        self.debt.store(0, Ordering::Release);
        self.valve_unit.store(unit, Ordering::Release);
        // SAFETY: `sh` is this module's registered shrinker. `batch` is a plain
        // long the reclaim path reads once per pass; either the old or the new
        // value is valid for it.
        unsafe { (&raw mut (*sh).batch).write_volatile(batch) };
        Ok(())
    }
}

#[pinned_drop]
impl PinnedDrop for Shared {
    fn drop(self: Pin<&mut Self>) {
        let sh = self.shrinker.load(Ordering::Acquire);
        if !sh.is_null() {
            // SAFETY: registered in `register_shrinker()` and freed only here.
            // Blocks until any running callback has returned, so none can
            // still be reading `self` after this line. The list goes second,
            // the same order the C filesystems use.
            unsafe { bindings::shrinker_free(sh) };
            // Every file is closed by now, so nothing should still be pinned,
            // but anything left would leak its slab item and make the cache
            // refuse to be destroyed, so release it.
            {
                let mut table = self.groups.lock();
                for e in table.entries.iter_mut() {
                    self.release_group_pins(e);
                }
            }
            // SAFETY: shrinker gone, no item left, so nothing can use the
            // list or the cache any more.
            unsafe {
                bindings::list_lru_destroy(self.lru.get());
                bindings::kmem_cache_destroy(self.item_cache.load(Ordering::Acquire));
            }
        }
    }
}

/// # Safety
/// Called by the kernel's shrinker core with the `shrinker` this module registered.
unsafe extern "C" fn pin_shrink_count(
    shrink: *mut bindings::shrinker,
    sc: *mut bindings::shrink_control,
) -> c_ulong {
    // SAFETY: `private_data` is the `Shared` pointer set in `register_shrinker()`,
    // valid until `Shared`'s drop has freed this shrinker.
    let shared = unsafe { &*(*shrink).private_data.cast::<Shared>() };
    // SAFETY: the shrinker core passes a valid `shrink_control`.
    let (nid, memcg) = unsafe { ((*sc).nid, (*sc).memcg) };
    // How many group-bound pins belong to the cgroup being reclaimed. A cgroup
    // with none of ours costs the kernel nothing: it is told "empty" and stops
    // asking.
    // SAFETY: `lru` was initialised in `register_shrinker()`.
    let n = unsafe { bindings::list_lru_count_one(shared.lru.get(), nid, memcg) };
    if n == 0 {
        shared.debt.store(0, Ordering::Release);
        return bindings::SHRINK_EMPTY as c_ulong;
    }
    // The kernel asks for about (count >> priority) * 2 objects per pass, and
    // ordinary reclaim runs at priority 12. Counted as groups (a few hundred),
    // that is zero: this shrinker is only asked once reclaim is in trouble, and
    // then for everything at once. Counted as pages it is asked a little on
    // every pass, in proportion to how hard the page cache is being scanned.
    if shared.valve_unit.load(Ordering::Acquire) == VALVE_PAGES {
        return n.saturating_mul(shared.pages_per_group_pin() as c_ulong);
    }
    n
}

/// Scratch space for the walk callback below.
struct Collect {
    slots: *mut usize,
    len: usize,
    cap: usize,
}

/// Runs under the list's own spinlock, so it must not sleep or allocate: it
/// only writes a slot number into a buffer allocated beforehand, and leaves
/// every item on the list (`LRU_SKIP`). It is how this module asks the kernel
/// "which of my pins belong to the cgroup being reclaimed".
///
/// # Safety
/// Called by `list_lru_walk_one` with `item` a live `LruItem::node` and `arg`
/// the `Collect` passed to it.
unsafe extern "C" fn collect_cb(
    item: *mut bindings::list_head,
    _list: *mut bindings::list_lru_one,
    arg: *mut c_void,
) -> bindings::lru_status {
    // SAFETY: `node` is the first field of the `repr(C)` `LruItem`.
    let slot = unsafe { (*item.cast::<LruItem>()).slot };
    // SAFETY: `arg` is the `Collect` owned by the caller for the whole walk.
    let c = unsafe { &mut *arg.cast::<Collect>() };
    if c.len < c.cap {
        // SAFETY: `len < cap` and the buffer holds `cap` slots.
        unsafe { c.slots.add(c.len).write(slot) };
        c.len += 1;
    }
    #[cfg(not(pinwheel_old_misc))]
    return bindings::lru_status::LRU_SKIP;
    #[cfg(pinwheel_old_misc)]
    return bindings::lru_status_LRU_SKIP;
}

/// # Safety
/// Called by the kernel's shrinker core with the `shrinker` this module registered.
unsafe extern "C" fn pin_shrink_scan(
    shrink: *mut bindings::shrinker,
    sc: *mut bindings::shrink_control,
) -> c_ulong {
    // SAFETY: as in `pin_shrink_count`.
    let shared = unsafe { &*(*shrink).private_data.cast::<Shared>() };
    // SAFETY: the shrinker core passes a valid `shrink_control`.
    let (nid, memcg, want) = unsafe { ((*sc).nid, (*sc).memcg, (*sc).nr_to_scan as usize) };

    // Counted in pages, a request is usually far smaller than one group. Keep
    // the running total and do nothing until it can pay for one. (The kernel's
    // own deferred count does not do this: it is also shifted by the priority.)
    let by_pages = shared.valve_unit.load(Ordering::Acquire) == VALVE_PAGES;
    let mut budget = 0usize;
    if by_pages {
        // SAFETY: as above; telling the core how much of the request was taken.
        unsafe { (*sc).nr_scanned = want as c_ulong };
        budget = shared.debt.fetch_add(want, Ordering::AcqRel) + want;
        if budget < shared.pages_per_group_pin() {
            return 0;
        }
    }

    // Step 1: which group-bound pins belong to the cgroup being reclaimed?
    // Buffer allocated GFP_NOWAIT: this runs inside reclaim, so it must not
    // recurse into it.
    // SAFETY: `lru` was initialised in `register_shrinker()`.
    let in_cgroup = unsafe { bindings::list_lru_count_one(shared.lru.get(), nid, memcg) } as usize;
    let cap = in_cgroup.min(MAX_GROUPS);
    if cap == 0 {
        return bindings::SHRINK_STOP as c_ulong;
    }
    let Ok(mut slots) = KVVec::<usize>::with_capacity(cap, GFP_NOWAIT) else {
        return bindings::SHRINK_STOP as c_ulong;
    };
    let mut collect = Collect {
        slots: slots.as_mut_ptr(),
        len: 0,
        cap,
    };
    let mut walk = cap as c_ulong;
    // SAFETY: `collect_cb` only writes into `collect`, which outlives the call.
    unsafe {
        bindings::list_lru_walk_one(
            shared.lru.get(),
            nid,
            memcg,
            Some(collect_cb),
            (&raw mut collect).cast::<c_void>(),
            &raw mut walk,
        )
    };
    // SAFETY: the callback initialised exactly `collect.len` entries.
    unsafe { slots.inc_len(collect.len) };

    // Step 2: release them, lowest combined (probability, deadline) value
    // first, whole groups only. try_lock, never lock: this callback runs INSIDE
    // memory reclaim, and the code that holds this same mutex (registering a
    // group, pinning) can itself allocate, and so can end up in reclaim. A
    // blocking lock here would deadlock that thread against itself.
    let Some(mut table) = shared.groups.try_lock() else {
        return bindings::SHRINK_STOP as c_ulong;
    };

    let mut released = 0usize;
    let mut released_pages = 0usize;
    while if by_pages {
        budget >= shared.pages_per_group_pin()
    } else {
        released < want.max(1)
    } {
        // (index in `slots`, index in the table, ranking key)
        let mut best: Option<(usize, usize, u64)> = None;
        for (si, slot) in slots.iter().enumerate() {
            if *slot == usize::MAX {
                continue;
            }
            let Some(ti) = table.entries.iter().position(|e| e.slot == *slot && e.pinned.is_some()) else {
                continue;
            };
            let key = shared.read_slot(*slot);
            if best.map_or(true, |(_, _, k)| key < k) {
                best = Some((si, ti, key));
            }
        }
        let Some((si, ti, key)) = best else { break };
        slots[si] = usize::MAX;
        let id = table.entries[ti].group_id;
        let n = shared.release_group_pins(&mut table.entries[ti]);
        table.entries[ti].released = true;
        released += 1;
        released_pages += n;
        budget = budget.saturating_sub(n);
        pr_info!(
            "pinwheel-pin: memory pressure, released group {} ({} pages, probability {})\n",
            id,
            n,
            key >> PROB_DEADLINE_BITS
        );
    }

    if by_pages {
        // What was spent leaves the debt; a rest smaller than a group stays.
        // Only done under the table lock, so the read and the subtract cannot
        // be interleaved with another release.
        let spent = released_pages.min(shared.debt.load(Ordering::Acquire));
        shared.debt.fetch_sub(spent, Ordering::AcqRel);
        return released_pages as c_ulong;
    }
    if released == 0 {
        bindings::SHRINK_STOP as c_ulong
    } else {
        released as c_ulong
    }
}

module! {
    type: RustPinwheelPinModule,
    name: "rust_pinwheel_pin",
    authors: ["pinwheel-llm"],
    description: "Cheap per-range page pinning via GUP-fast, no FOLL_WRITE, no mmap_lock",
    license: "GPL",
}

// The older MiscDevice API cannot hand per-device data to `open()`, and its file
// operations do not name an owner module, so on that tree both are done here: the
// shared state is reached through a global, and every open file holds a module
// reference so `rmmod` is refused while one exists (without it, unloading with
// the device open would run freed code).
#[cfg(pinwheel_old_misc)]
static SHARED_PTR: AtomicPtr<Shared> = AtomicPtr::new(core::ptr::null_mut());
#[cfg(pinwheel_old_misc)]
static MODULE_PTR: AtomicPtr<bindings::module> = AtomicPtr::new(core::ptr::null_mut());

/// Owns the global's reference to [`Shared`]. Declared after the registration in
/// the module struct, so it is dropped after the device is gone.
#[cfg(pinwheel_old_misc)]
struct SharedGlobal;

#[cfg(pinwheel_old_misc)]
impl SharedGlobal {
    fn publish() -> Result<Self> {
        let shared = new_shared()?;
        SHARED_PTR.store(Arc::into_raw(shared).cast_mut(), Ordering::Release);
        Ok(SharedGlobal)
    }

    fn get() -> Result<Arc<Shared>> {
        let ptr = SHARED_PTR.load(Ordering::Acquire);
        if ptr.is_null() {
            return Err(ENODEV);
        }
        // SAFETY: `ptr` came from `Arc::into_raw` and the global's reference is
        // only given up after the device is deregistered and no file is open.
        let global = unsafe { Arc::from_raw(ptr) };
        let mine = global.clone();
        // Hand the global's own reference back without dropping it.
        let _ = Arc::into_raw(global);
        Ok(mine)
    }
}

#[cfg(pinwheel_old_misc)]
impl Drop for SharedGlobal {
    fn drop(&mut self) {
        let ptr = SHARED_PTR.swap(core::ptr::null_mut(), Ordering::AcqRel);
        if !ptr.is_null() {
            // SAFETY: gives up exactly the reference `publish()` leaked.
            drop(unsafe { Arc::from_raw(ptr) });
        }
    }
}

#[cfg(pinwheel_old_misc)]
#[pin_data]
struct RustPinwheelPinModule {
    #[pin]
    _miscdev: MiscDeviceRegistration<RustPinwheelPin>,
    _shared: SharedGlobal,
}

#[cfg(pinwheel_old_misc)]
impl kernel::InPlaceModule for RustPinwheelPinModule {
    fn init(module: &'static ThisModule) -> impl PinInit<Self, Error> {
        pr_info!("pinwheel-pin: loaded\n");
        MODULE_PTR.store(module.as_ptr(), Ordering::Release);

        let options = MiscDeviceOptions {
            name: c"pinwheel-pin",
        };

        // The shared state is published BEFORE the device appears.
        try_pin_init!(Self {
            _shared: SharedGlobal::publish()?,
            _miscdev <- MiscDeviceRegistration::register(options),
        })
    }
}

#[cfg(not(pinwheel_old_misc))]
#[pin_data]
struct RustPinwheelPinModule {
    #[pin]
    _miscdev: MiscDeviceRegistration<RustPinwheelPin>,
}

#[cfg(not(pinwheel_old_misc))]
impl kernel::InPlaceModule for RustPinwheelPinModule {
    fn init(_module: &'static ThisModule) -> impl PinInit<Self, Error> {
        pr_info!("pinwheel-pin: loaded\n");

        let options = MiscDeviceOptions {
            name: c"pinwheel-pin",
        };

        try_pin_init!(Self {
            // SAFETY: `_miscdev` is stored in `RustPinwheelPinModule` and dropped when the
            // module is unloaded; `mem::forget()` is never called on it.
            _miscdev <- unsafe {
                MiscDeviceRegistration::register(options, try_pin_init!(RustPinwheelPin {
                    // `?` only works inside a try_pin_init! field expression, not in a
                    // bare `let` before the macro, since this whole function's own
                    // return type is `impl PinInit<_, Error>`, not `Result`.
                    shared: new_shared()?,
                }))
            },
        })
    }
}

/// Data shared by every open file of this device. Each open file still
/// tracks its own pinned ranges independently in [`RustPinwheelPinFile`],
/// so a pin never outlives the fd that requested it and two unrelated
/// callers can never see or release each other's pins directly. But the
/// page COUNT has to be shared, or the per-file cap below is not a real
/// limit (see `MAX_TOTAL_PINNED_PAGES`'s own comment).
#[cfg(not(pinwheel_old_misc))]
#[pin_data]
struct RustPinwheelPin {
    shared: Arc<Shared>,
}

#[cfg(pinwheel_old_misc)]
struct RustPinwheelPin;

struct Inner {
    entries: KVVec<PinnedEntry>,
    total_pages: usize,
}

/// One module reference, held by each open file on the older API (see
/// `SHARED_PTR`). The put happens while this module's own code is still
/// returning, so an `rmmod` racing the last close within those few
/// instructions is not covered; closing everything, then unloading, is.
#[cfg(pinwheel_old_misc)]
struct ModuleRef;

#[cfg(pinwheel_old_misc)]
impl ModuleRef {
    fn get() -> Result<Self> {
        // SAFETY: `MODULE_PTR` is this module, stored in `init` before the device exists.
        if unsafe { bindings::try_module_get(MODULE_PTR.load(Ordering::Acquire)) } {
            Ok(ModuleRef)
        } else {
            Err(ENODEV)
        }
    }
}

#[cfg(pinwheel_old_misc)]
impl Drop for ModuleRef {
    fn drop(&mut self) {
        // SAFETY: gives back the reference `get()` took.
        unsafe { bindings::module_put(MODULE_PTR.load(Ordering::Acquire)) };
    }
}

/// Data stored per open file of this device.
#[pin_data(PinnedDrop)]
struct RustPinwheelPinFile {
    #[pin]
    inner: Mutex<Inner>,
    dev: ARef<Device>,
    /// Everything shared device-wide (page counters, the group table, the
    /// probability channel's pages, the shrinker), cloned (a refcount bump,
    /// not a copy) from the device-wide one at `open()`.
    shared: Arc<Shared>,
    /// This open file's identity, so a group-bound pin can be traced back to
    /// the file that made it (released on that file's close, unpinnable only
    /// by it), now that such pins live in the shared group table instead of
    /// this file's own `Inner`.
    owner: usize,
    /// Keeps the module loaded while this file is open. Last field on purpose:
    /// everything above is torn down before the reference is given back.
    #[cfg(pinwheel_old_misc)]
    _module: ModuleRef,
}

#[vtable]
impl MiscDevice for RustPinwheelPin {
    #[cfg(not(pinwheel_old_misc))]
    type File = Pin<KBox<RustPinwheelPinFile>>;
    #[cfg(pinwheel_old_misc)]
    type Ptr = Pin<KBox<RustPinwheelPinFile>>;

    fn open(
        _file: &File,
        misc: &MiscDeviceRegistration<Self>,
    ) -> Result<Pin<KBox<RustPinwheelPinFile>>> {
        let dev = ARef::from(misc.device());
        dev_info!(dev, "pinwheel-pin: device opened\n");
        // Newer API: `MiscDeviceRegistration<T>: Deref<Target = T>`, so
        // `misc.shared` reaches the device-wide field. Older API: the global.
        #[cfg(not(pinwheel_old_misc))]
        let shared = misc.shared.clone();
        #[cfg(pinwheel_old_misc)]
        let shared = SharedGlobal::get()?;
        let owner = shared.next_owner.fetch_add(1, Ordering::Relaxed);
        #[cfg(pinwheel_old_misc)]
        let module_ref = ModuleRef::get()?;

        KBox::try_pin_init(
            try_pin_init! {
                RustPinwheelPinFile {
                    inner <- new_mutex!(Inner {
                        entries: KVVec::new(),
                        total_pages: 0,
                    }),
                    dev: dev,
                    shared: shared,
                    owner: owner,
                    #[cfg(pinwheel_old_misc)]
                    _module: module_ref,
                }
            },
            GFP_KERNEL,
        )
    }

    fn mmap(me: Pin<&RustPinwheelPinFile>, _file: &File, vma: &VmaNew) -> Result {
        // The probability channel is the only thing this device lets userspace
        // mmap, and it is a fixed size: every registered group's slot, no more,
        // no less, mapped read-write and shared, same physical pages every time.
        let want = me.shared.prob_pages.len() * PAGE_SIZE;
        if vma.end() - vma.start() != want {
            dev_err!(
                me.dev,
                "pinwheel-pin: mmap size must be exactly {} bytes ({} prob-channel pages)\n",
                want,
                me.shared.prob_pages.len()
            );
            return Err(EINVAL);
        }

        let mixed = vma.set_mixedmap();
        for (i, page) in me.shared.prob_pages.iter().enumerate() {
            mixed.vm_insert_page(vma.start() + i * PAGE_SIZE, page)?;
        }
        Ok(())
    }

    fn ioctl(me: Pin<&RustPinwheelPinFile>, _file: &File, cmd: u32, arg: usize) -> Result<isize> {
        let arg = UserPtr::from_addr(arg);
        match cmd {
            PINWHEEL_PIN | PINWHEEL_UNPIN => {
                let range = UserSlice::new(arg, core::mem::size_of::<PinRange>())
                    .reader()
                    .read::<PinRange>()?;
                match cmd {
                    PINWHEEL_PIN => me.pin(range),
                    PINWHEEL_UNPIN => me.unpin(range),
                    _ => unreachable!(),
                }
            }
            PINWHEEL_REGISTER_GROUP | PINWHEEL_UNREGISTER_GROUP => {
                let group = UserSlice::new(arg, core::mem::size_of::<GroupRange>())
                    .reader()
                    .read::<GroupRange>()?;
                match cmd {
                    PINWHEEL_REGISTER_GROUP => me.register_group(group),
                    PINWHEEL_UNREGISTER_GROUP => me.unregister_group(group),
                    _ => unreachable!(),
                }
            }
            PINWHEEL_RELEASED => me.take_released(arg),
            PINWHEEL_VALVE => {
                let unit = UserSlice::new(arg, core::mem::size_of::<u64>())
                    .reader()
                    .read::<u64>()?;
                // Changing the valve changes how every client's pins are released, so a
                // change needs CAP_SYS_ADMIN. Setting the value it already has is allowed,
                // so an unprivileged controller that asks for the default still works.
                let current = if me.shared.valve_unit.load(Ordering::Acquire) == VALVE_PAGES { 1 } else { 0 };
                // SAFETY: plain query of the current task's capabilities.
                if unit != current && !unsafe { capable(CAP_SYS_ADMIN) } {
                    return Err(EPERM);
                }
                me.shared.set_valve(unit)?;
                Ok(0)
            }
            _ => {
                dev_err!(me.dev, "pinwheel-pin: unrecognised ioctl {}\n", cmd);
                Err(ENOTTY)
            }
        }
    }
}

impl RustPinwheelPinFile {
    fn pin(&self, range: PinRange) -> Result<isize> {
        if range.len == 0 {
            return Err(EINVAL);
        }
        // Page-align the same way pin_user_pages_fast expects: the whole
        // range from the first byte's page through the last byte's page.
        let page_size = 4096u64; // PAGE_SIZE on this arch, not re-derived here
        let end = range
            .uaddr
            .checked_add(range.len)
            .ok_or(EOVERFLOW)?
            .checked_add(page_size - 1)
            .ok_or(EOVERFLOW)?
            & !(page_size - 1);
        let start = range.uaddr & !(page_size - 1);
        let nr_pages = ((end - start) / page_size) as usize;

        if nr_pages == 0 || nr_pages > i32::MAX as usize {
            return Err(EINVAL);
        }

        // A range that starts exactly where a registered group starts is a
        // group-bound pin: its pages go in the shared group table where
        // the memory-pressure shrinker can see them. Anything else takes the
        // original path below, untouched. Decided at pin time: a group
        // registered after this check just pins as a plain range, harmlessly.
        let grouped = self
            .shared
            .groups
            .lock()
            .entries
            .iter()
            .any(|e| e.uaddr == range.uaddr);
        if grouped {
            return self.pin_grouped(range.uaddr, start, nr_pages);
        }

        // Reserve against the device-wide cap before doing anything else. A
        // racing fetch_add from another fd can transiently push the shared
        // counter over the cap between this add and the check just below;
        // whichever caller(s) pushed it over roll their own reservation
        // back immediately, so the counter never settles above the cap,
        // it just means two concurrent callers near the limit might both
        // briefly see an inflated value before one of them backs off.
        let reserved_total = self.shared.total_pages.fetch_add(nr_pages, Ordering::AcqRel) + nr_pages;
        if reserved_total > MAX_TOTAL_PINNED_PAGES {
            self.shared.total_pages.fetch_sub(nr_pages, Ordering::AcqRel);
            dev_err!(
                self.dev,
                "pinwheel-pin: refusing to pin {} pages, over the device-wide {} page cap\n",
                nr_pages,
                MAX_TOTAL_PINNED_PAGES
            );
            return Err(edquot());
        }

        let mut guard = self.inner.lock();
        if guard.total_pages + nr_pages > MAX_PINNED_PAGES {
            drop(guard);
            self.shared.total_pages.fetch_sub(nr_pages, Ordering::AcqRel);
            dev_err!(
                self.dev,
                "pinwheel-pin: refusing to pin {} pages, over the {} page cap\n",
                nr_pages,
                MAX_PINNED_PAGES
            );
            return Err(edquot());
        }

        let scratch: KVVec<*mut bindings::page> = KVVec::with_capacity(nr_pages, GFP_KERNEL)?;
        let (ptr, _zero_len, cap) = scratch.into_raw_parts();

        // SAFETY: `ptr` is valid for `nr_pages` (== `cap`) writes, just allocated above.
        // `FOLL_LONGTERM` without `FOLL_WRITE`: a read-intent, indefinite-duration pin,
        // matching mm/gup.c's own documented contract for userspace-controlled long-term
        // pins, deliberately not asking for write access (see the module doc comment).
        let ret = unsafe { pin_user_pages_fast(start, nr_pages as i32, FOLL_LONGTERM, ptr) };

        if ret <= 0 {
            // Nothing pinned: reconstruct a zero-length vec at this allocation so it is
            // freed normally instead of leaked, then report the failure.
            // SAFETY: `ptr`/`cap` came from `into_raw_parts()` on the line above, and no
            // element was written since `pin_user_pages_fast` returned `ret <= 0`.
            drop(unsafe { KVVec::from_raw_parts(ptr, 0, cap) });
            drop(guard);
            self.shared.total_pages.fetch_sub(nr_pages, Ordering::AcqRel);
            dev_err!(
                self.dev,
                "pinwheel-pin: pin_user_pages_fast wanted {} got {}\n",
                nr_pages,
                ret
            );
            return Err(EFAULT);
        }
        if ret != nr_pages as i32 {
            // Partial pin: reconstruct with the real length so the pages actually
            // returned get released, instead of leaking them.
            // SAFETY: `pin_user_pages_fast` wrote exactly `ret` valid page pointers
            // starting at `ptr`, which came from `into_raw_parts()` above.
            let mut partial = unsafe { KVVec::from_raw_parts(ptr, ret as usize, cap) };
            // SAFETY: these are exactly the `ret` pages just pinned above.
            unsafe { unpin_user_pages(partial.as_mut_ptr(), partial.len() as u64) };
            drop(partial);
            drop(guard);
            self.shared.total_pages.fetch_sub(nr_pages, Ordering::AcqRel);
            dev_err!(
                self.dev,
                "pinwheel-pin: pin_user_pages_fast wanted {} got {}\n",
                nr_pages,
                ret
            );
            return Err(EFAULT);
        }
        // SAFETY: `pin_user_pages_fast` returned exactly `nr_pages`, so every one of
        // the `cap` (== `nr_pages`) slots was written by the call above.
        let pages = unsafe { KVVec::from_raw_parts(ptr, nr_pages, cap) };

        guard.total_pages += nr_pages;
        guard.entries.push(
            PinnedEntry {
                uaddr: range.uaddr,
                pages,
                lru_item: None,
            },
            GFP_KERNEL,
        )?;

        dev_dbg!(
            self.dev,
            "pinwheel-pin: pinned {} pages at {:#x}\n",
            nr_pages,
            range.uaddr
        );
        Ok(0)
    }

    fn unpin(&self, range: PinRange) -> Result<isize> {
        let mut guard = self.inner.lock();
        let Some(idx) = guard.entries.iter().position(|e| e.uaddr == range.uaddr) else {
            // Not one of this file's plain pins, so it may be a group-bound one.
            drop(guard);
            return self.unpin_grouped(range.uaddr);
        };

        let mut entry = guard.entries.remove(idx).map_err(|_| ENOENT)?;
        guard.total_pages -= entry.pages.len();
        self.shared.total_pages.fetch_sub(entry.pages.len(), Ordering::AcqRel);

        // SAFETY: these are exactly the pages this same entry pinned in
        // `pin()` above, never unpinned since (removed from `entries` the
        // only other place that happens, right here).
        unsafe { unpin_user_pages(entry.pages.as_mut_ptr(), entry.pages.len() as u64) };

        dev_dbg!(
            self.dev,
            "pinwheel-pin: unpinned {} pages at {:#x}\n",
            entry.pages.len(),
            range.uaddr
        );
        Ok(0)
    }

    /// Pins `nr_pages` pages starting at `start` and returns the page list,
    /// cleaning up after itself on any failure. Used by the group-bound path
    /// only, the plain path above keeps its own inline copy of this logic.
    fn gup(&self, start: u64, nr_pages: usize) -> Result<KVVec<*mut bindings::page>> {
        let scratch: KVVec<*mut bindings::page> = KVVec::with_capacity(nr_pages, GFP_KERNEL)?;
        let (ptr, _zero_len, cap) = scratch.into_raw_parts();
        // SAFETY: `ptr` is valid for `nr_pages` (== `cap`) writes, just allocated.
        // Same flags and reasoning as in `pin()`.
        let ret = unsafe { pin_user_pages_fast(start, nr_pages as i32, FOLL_LONGTERM, ptr) };
        if ret <= 0 {
            // SAFETY: nothing was written, so a zero-length vec at this allocation frees it.
            drop(unsafe { KVVec::from_raw_parts(ptr, 0, cap) });
            dev_err!(self.dev, "pinwheel-pin: pin_user_pages_fast wanted {} got {}\n", nr_pages, ret);
            return Err(EFAULT);
        }
        if ret != nr_pages as i32 {
            // SAFETY: exactly `ret` page pointers were written.
            let mut partial = unsafe { KVVec::from_raw_parts(ptr, ret as usize, cap) };
            // SAFETY: these are exactly the `ret` pages just pinned.
            unsafe { unpin_user_pages(partial.as_mut_ptr(), partial.len() as u64) };
            dev_err!(self.dev, "pinwheel-pin: pin_user_pages_fast wanted {} got {}\n", nr_pages, ret);
            return Err(EFAULT);
        }
        // SAFETY: all `nr_pages` slots were written by the call above.
        Ok(unsafe { KVVec::from_raw_parts(ptr, nr_pages, cap) })
    }

    /// Group-bound pin: same caps as a plain pin, same reserve-then-roll-back
    /// counting, but the pages are stored in the group table so the shrinker
    /// can release them under memory pressure.
    fn pin_grouped(&self, uaddr: u64, start: u64, nr_pages: usize) -> Result<isize> {
        let reserved = self.shared.total_pages.fetch_add(nr_pages, Ordering::AcqRel) + nr_pages;
        if reserved > MAX_TOTAL_PINNED_PAGES {
            self.shared.total_pages.fetch_sub(nr_pages, Ordering::AcqRel);
            dev_err!(
                self.dev,
                "pinwheel-pin: refusing to pin {} pages, over the device-wide {} page cap\n",
                nr_pages,
                MAX_TOTAL_PINNED_PAGES
            );
            return Err(edquot());
        }
        let res = self.pin_grouped_reserved(uaddr, start, nr_pages);
        if res.is_err() {
            self.shared.total_pages.fetch_sub(nr_pages, Ordering::AcqRel);
        }
        res
    }

    fn pin_grouped_reserved(&self, uaddr: u64, start: u64, nr_pages: usize) -> Result<isize> {
        // Per-file cap: this file's plain pins plus its group-bound ones. The
        // group-bound total is summed from the table (not a per-file counter)
        // because the shrinker can release them without touching this file.
        let plain = self.inner.lock().total_pages;
        {
            let table = self.shared.groups.lock();
            let mut owned = 0usize;
            let mut free_group = false;
            for e in table.entries.iter() {
                if e.uaddr == uaddr && e.pinned.is_none() {
                    free_group = true;
                }
                if e.owner == self.owner {
                    owned += e.pinned.as_ref().map_or(0, |p| p.pages.len());
                }
            }
            if !free_group {
                return Err(EBUSY);
            }
            if plain + owned + nr_pages > MAX_PINNED_PAGES {
                dev_err!(
                    self.dev,
                    "pinwheel-pin: refusing to pin {} pages, over the {} page cap\n",
                    nr_pages,
                    MAX_PINNED_PAGES
                );
                return Err(edquot());
            }
        }

        // No lock held across the pin itself: it can fault pages in, which can
        // allocate, which can enter reclaim, which is where the shrinker runs.
        let mut pages = self.gup(start, nr_pages)?;

        // The cgroup bookkeeping node (see `LruItem`), allocated in THIS task's
        // context so it is charged to this task's cgroup, and through
        // `kmem_cache_alloc_lru` so that cgroup gets its own sublist.
        // SAFETY: cache and list are initialised, the object is initialised
        // right below before anyone can see it.
        let raw = unsafe {
            bindings::kmem_cache_alloc_lru_noprof(
                self.shared.item_cache.load(Ordering::Acquire),
                self.shared.lru.get(),
                bindings::GFP_KERNEL,
            )
        }
        .cast::<LruItem>();
        let Some(item) = core::ptr::NonNull::new(raw) else {
            // SAFETY: exactly the pages `gup()` just pinned, not stored anywhere.
            unsafe { unpin_user_pages(pages.as_mut_ptr(), pages.len() as u64) };
            return Err(ENOMEM);
        };
        // An empty circular list head, what the kernel's own INIT_LIST_HEAD does.
        // SAFETY: `raw` is a fresh allocation big enough for an `LruItem`.
        unsafe {
            let node = &raw mut (*raw).node;
            (*node).next = node;
            (*node).prev = node;
            (*raw).slot = 0;
        }

        let mut table = self.shared.groups.lock();
        let Some(idx) = table
            .entries
            .iter()
            .position(|e| e.uaddr == uaddr && e.pinned.is_none())
        else {
            // The group was unregistered or pinned by someone else while this
            // call was pinning: give the pages straight back.
            drop(table);
            // SAFETY: exactly the pages `gup()` just pinned, not stored anywhere,
            // and the item was never put on the list.
            unsafe {
                unpin_user_pages(pages.as_mut_ptr(), pages.len() as u64);
                bindings::kmem_cache_free(self.shared.item_cache.load(Ordering::Acquire), raw.cast());
            }
            return Err(ENOENT);
        };
        // SAFETY: `item` is the live object allocated above.
        unsafe { (*raw).slot = table.entries[idx].slot };
        // SAFETY: `lru` is initialised, `item` is live and is removed from the
        // list (in `release_group_pins`) before it is freed.
        let added = unsafe { bindings::list_lru_add_obj(self.shared.lru.get(), &raw mut (*raw).node) };
        if !added {
            drop(table);
            // SAFETY: as above, nothing stored anywhere yet.
            unsafe {
                unpin_user_pages(pages.as_mut_ptr(), pages.len() as u64);
                bindings::kmem_cache_free(self.shared.item_cache.load(Ordering::Acquire), raw.cast());
            }
            return Err(ENOMEM);
        }
        let group_id = table.entries[idx].group_id;
        self.shared.grouped_pages.fetch_add(nr_pages, Ordering::AcqRel);
        self.shared.grouped_pins.fetch_add(1, Ordering::AcqRel);
        table.entries[idx].pinned = Some(PinnedEntry {
            uaddr,
            pages,
            lru_item: Some(LruItemPtr(item)),
        });
        table.entries[idx].owner = self.owner;
        table.entries[idx].released = false;
        dev_dbg!(
            self.dev,
            "pinwheel-pin: pinned group {} ({} pages at {:#x})\n",
            group_id,
            nr_pages,
            uaddr
        );
        Ok(0)
    }

    fn take_released(&self, arg: UserPtr) -> Result<isize> {
        let mut map = ReleasedMap {
            bits: [0; MAX_GROUPS / 64],
        };
        let mut count = 0isize;
        {
            let mut table = self.shared.groups.lock();
            for e in table.entries.iter_mut() {
                if e.owner == self.owner && e.released && e.slot < MAX_GROUPS {
                    map.bits[e.slot / 64] |= 1u64 << (e.slot % 64);
                    e.released = false;
                    count += 1;
                }
            }
        }
        // Written after the lock is dropped: a fault on the user buffer must
        // not happen while the group table is held. If the write fails the bits
        // are lost, which only means the caller sees a release late, as an
        // ENOENT from its next UNPIN of that group.
        UserSlice::new(arg, core::mem::size_of::<ReleasedMap>())
            .writer()
            .write(&map)?;
        Ok(count)
    }

    fn unpin_grouped(&self, uaddr: u64) -> Result<isize> {
        let mut table = self.shared.groups.lock();
        let Some(e) = table.entries.iter_mut().find(|e| {
            e.owner == self.owner && e.pinned.as_ref().is_some_and(|p| p.uaddr == uaddr)
        }) else {
            return Err(ENOENT);
        };
        let id = e.group_id;
        let n = self.shared.release_group_pins(e);
        e.released = false;
        dev_dbg!(self.dev, "pinwheel-pin: unpinned group {} ({} pages)\n", id, n);
        Ok(0)
    }

    fn register_group(&self, g: GroupRange) -> Result<isize> {
        if g.len == 0 {
            return Err(EINVAL);
        }

        let mut table = self.shared.groups.lock();

        // Assign a stable slot before touching anything else: reuse a freed
        // one if one exists, otherwise hand out the next never-used number.
        // This IS the real group-count cap now (MAX_GROUPS slots exist,
        // full stop), the old plain `entries.len() >= MAX_GROUPS` check is
        // gone because it is exactly equivalent whenever free_slots is
        // empty, and wrong (too strict) whenever it is not.
        let slot = if let Some(s) = table.free_slots.pop() {
            s
        } else if table.next_new_slot < MAX_GROUPS {
            let s = table.next_new_slot;
            table.next_new_slot += 1;
            s
        } else {
            dev_err!(
                self.dev,
                "pinwheel-pin: refusing to register group {}, at the {} group-count cap\n",
                g.group_id,
                MAX_GROUPS
            );
            return Err(edquot());
        };

        // From here on, every early return must give `slot` back to
        // `free_slots` first, or it leaks forever: never reused, not
        // attached to any live entry either.
        let new_total = match table.total_bytes.checked_add(g.len as usize) {
            Some(t) if t <= MAX_GROUP_BYTES => t,
            _ => {
                let _ = table.free_slots.push(slot, GFP_KERNEL);
                dev_err!(
                    self.dev,
                    "pinwheel-pin: refusing to register group {}, over the device-wide {} byte cap\n",
                    g.group_id,
                    MAX_GROUP_BYTES
                );
                return Err(edquot());
            }
        };

        if let Err(e) = table.entries.push(
            GroupEntry {
                group_id: g.group_id,
                uaddr: g.uaddr,
                len: g.len,
                slot,
                pinned: None,
                owner: 0,
                registrant: self.owner,
                released: false,
            },
            GFP_KERNEL,
        ) {
            let _ = table.free_slots.push(slot, GFP_KERNEL);
            return Err(e.into());
        }
        table.total_bytes = new_total;

        dev_dbg!(
            self.dev,
            "pinwheel-pin: registered group {} at {:#x}, {} bytes, slot {} ({} groups, {} bytes total)\n",
            g.group_id,
            g.uaddr,
            g.len,
            slot,
            table.entries.len(),
            table.total_bytes
        );
        Ok(slot as isize)
    }

    fn unregister_group(&self, g: GroupRange) -> Result<isize> {
        let mut table = self.shared.groups.lock();
        let idx = table
            .entries
            .iter()
            .position(|e| e.group_id == g.group_id)
            .ok_or(ENOENT)?;
        let reg = table.entries[idx].registrant;
        if reg != self.owner && reg != NO_REGISTRANT {
            // SAFETY: plain query of the current task's capabilities.
            if !unsafe { capable(CAP_SYS_ADMIN) } {
                return Err(EPERM);
            }
        }

        let mut entry = table.entries.remove(idx).map_err(|_| ENOENT)?;
        table.total_bytes -= entry.len as usize;
        // A group that goes away takes its pins with it, and its probability
        // slot is zeroed so the next group to reuse the slot starts clean.
        self.shared.release_group_pins(&mut entry);
        self.shared.clear_slot(entry.slot);
        let _ = table.free_slots.push(entry.slot, GFP_KERNEL);

        dev_dbg!(
            self.dev,
            "pinwheel-pin: unregistered group {} at {:#x}\n",
            entry.group_id,
            entry.uaddr
        );
        Ok(0)
    }
}

#[pinned_drop]
impl PinnedDrop for RustPinwheelPinFile {
    fn drop(self: Pin<&mut Self>) {
        // Crash-safety: release anything the caller never explicitly
        // unpinned. A pin must never outlive the fd that requested it,
        // or a crashed or killed client would leak a permanent pin.
        let mut guard = self.inner.lock();
        for entry in guard.entries.iter_mut() {
            // SAFETY: these pages were pinned by this same device instance
            // and have not been unpinned (this is the only remaining
            // reference to them, the file is being torn down).
            unsafe { unpin_user_pages(entry.pages.as_mut_ptr(), entry.pages.len() as u64) };
            self.shared.total_pages.fetch_sub(entry.pages.len(), Ordering::AcqRel);
        }
        // Same rule for group-bound pins this file made, which live in the shared table.
        {
            let mut table = self.shared.groups.lock();
            for e in table.entries.iter_mut() {
                if e.owner == self.owner {
                    self.shared.release_group_pins(e);
                }
                if e.registrant == self.owner {
                    e.registrant = NO_REGISTRANT;
                }
            }
        }
        dev_info!(
            self.dev,
            "pinwheel-pin: device closed, released {} leftover ranges\n",
            guard.entries.len()
        );
    }
}
