#![no_std]
#![no_main]

use aya_ebpf::{
    helpers::{bpf_get_current_pid_tgid, bpf_ktime_get_ns},
    macros::{kprobe, map, tracepoint, uprobe, uretprobe},
    maps::{Array, RingBuf},
    programs::{ProbeContext, RetProbeContext, TracePointContext},
};
use recorder_common::{
    Event, KIND_MMAP_FAULT, KIND_PAGE_ADD, KIND_PAGE_EVICT, KIND_TOKEN_END, KIND_TOKEN_START,
};

// Page size assumed by the model file reads. Matches the kernel's own
// tracepoint print fmt (`index << 12`, i.e. 4096 bytes), confirmed with:
// sudo cat /sys/kernel/tracing/events/filemap/mm_filemap_add_to_page_cache/format
const PAGE_SIZE: u64 = 4096;

// Index 0 holds the tgid (process id) of the process we are recording.
// Userspace sets this before attaching. 0 means "not configured yet",
// and no real process ever has tgid 0, so nothing matches until it is set.
#[map]
static TARGET_TGID: Array<u32> = Array::with_max_entries(1, 0);

// Index 0 holds how many decode calls have started so far. 0 means no
// call has started yet (model load / before the first token).
#[map]
static DECODE_CALLS: Array<u64> = Array::with_max_entries(1, 0);

// Inode and device of the model file, so events on any other file this
// process happens to touch are left out. Both are needed: inode numbers
// repeat across filesystems (see docs/data-format.md).
#[map]
static TARGET_INO: Array<u64> = Array::with_max_entries(1, 0);
#[map]
static TARGET_DEV: Array<u32> = Array::with_max_entries(1, 0);

// 1 if page_reads.csv's full per-page trace is wanted (--trace-pages),
// 0 for per_token.csv's counts only. Measured cost of always tracing
// pages: about 2.25x slower decoding at a 60% cap (one ring buffer
// write per page touch, on the model's own hot path). These two in-
// kernel counters let per_token.csv stay correct and cheap either way.
#[map]
static TRACE_PAGES: Array<u32> = Array::with_max_entries(1, 0);
#[map]
static BYTES_SINCE_START: Array<u64> = Array::with_max_entries(1, 0);
#[map]
static FAULTS_SINCE_START: Array<u64> = Array::with_max_entries(1, 0);

// Events for userspace: page-cache reads (only with --trace-pages) and
// token start/end markers (always). 256 KiB, then 64 MiB, both measured
// too small: at a tight cap with --trace-pages on, page events alone
// can run past 500k/sec, and gzip compression on the userspace side
// (see page_reads in recorder/src/main.rs) is slow enough that bursts
// can fill even 64 MiB before it drains. Confirmed directly: a real
// run reported over 5 million DROPPED_EVENTS at 64 MiB. See also the
// faster compression level chosen on the userspace side for the same
// reason.
#[map]
static EVENTS: RingBuf = RingBuf::with_byte_size(256 * 1024 * 1024, 0);

// Counts events EVENTS.output() failed to deliver (buffer full). Expected
// to be 0. A nonzero value here means the CSVs are missing data, per
// docs/data-format.md's dropped_events run card field.
#[map]
static DROPPED_EVENTS: Array<u64> = Array::with_max_entries(1, 0);

fn emit(event: Event) {
    if EVENTS.output(event, 0).is_err() {
        let dropped = DROPPED_EVENTS.get(0).copied().unwrap_or(0);
        let _ = DROPPED_EVENTS.set(0, dropped + 1, 0);
    }
}

fn current_token_index() -> i64 {
    let calls = DECODE_CALLS.get(0).copied().unwrap_or(0);
    if calls == 0 { -1 } else { (calls - 1) as i64 }
}

fn tracing_pages() -> bool {
    TRACE_PAGES.get(0).copied().unwrap_or(0) != 0
}

#[uprobe]
pub fn token_boundary(_ctx: ProbeContext) -> u32 {
    let pid_tgid = bpf_get_current_pid_tgid();
    let tid = pid_tgid as u32;
    let calls = DECODE_CALLS.get(0).copied().unwrap_or(0);
    let _ = DECODE_CALLS.set(0, calls + 1, 0);
    let _ = BYTES_SINCE_START.set(0, 0u64, 0);
    let _ = FAULTS_SINCE_START.set(0, 0u64, 0);

    emit(Event {
        kind: KIND_TOKEN_START,
        tid,
        timestamp_ns: unsafe { bpf_ktime_get_ns() },
        token_index: calls as i64, // 0-based: this call is `calls`
        file_offset: 0,
        length: 0,
        bytes_read: 0,
        major_faults: 0,
        pfn: 0,
    });
    0
}

#[uretprobe]
pub fn token_boundary_end(_ctx: RetProbeContext) -> u32 {
    let pid_tgid = bpf_get_current_pid_tgid();
    let tid = pid_tgid as u32;

    emit(Event {
        kind: KIND_TOKEN_END,
        tid,
        timestamp_ns: unsafe { bpf_ktime_get_ns() },
        token_index: current_token_index(),
        file_offset: 0,
        length: 0,
        bytes_read: BYTES_SINCE_START.get(0).copied().unwrap_or(0),
        major_faults: FAULTS_SINCE_START.get(0).copied().unwrap_or(0),
        pfn: 0,
    });
    0
}

// Checks this event is on our target process and our target file. Used
// by every filemap tracepoint before it does anything else, traced or not.
fn is_target_file(i_ino: u64, s_dev: u32) -> bool {
    let target_tgid = TARGET_TGID.get(0).copied().unwrap_or(0);
    if target_tgid == 0 {
        return false;
    }
    let pid_tgid = bpf_get_current_pid_tgid();
    let tgid = (pid_tgid >> 32) as u32;
    if tgid != target_tgid {
        return false;
    }
    let target_ino = TARGET_INO.get(0).copied().unwrap_or(0);
    let target_dev = TARGET_DEV.get(0).copied().unwrap_or(0);
    i_ino == target_ino && s_dev == target_dev
}

fn emit_page_event(index: u64, length: u32, kind: u8, pfn: u64) {
    let pid_tgid = bpf_get_current_pid_tgid();
    emit(Event {
        kind,
        tid: pid_tgid as u32,
        timestamp_ns: unsafe { bpf_ktime_get_ns() },
        token_index: current_token_index(),
        file_offset: index * PAGE_SIZE,
        length,
        bytes_read: 0,
        major_faults: 0,
        pfn,
    });
}

#[tracepoint]
pub fn recorder(ctx: TracePointContext) -> u32 {
    match try_add(ctx) {
        Ok(ret) => ret,
        Err(ret) => ret,
    }
}

fn try_add(ctx: TracePointContext) -> Result<u32, u32> {
    // Offsets come from:
    // sudo cat /sys/kernel/tracing/events/filemap/mm_filemap_add_to_page_cache/format
    let i_ino: u64 = unsafe { ctx.read_at(16).map_err(|_| 1u32)? };
    let s_dev: u32 = unsafe { ctx.read_at(32).map_err(|_| 1u32)? };
    if !is_target_file(i_ino, s_dev) {
        return Ok(0);
    }
    let index: u64 = unsafe { ctx.read_at(24).map_err(|_| 1u32)? };
    let order: u8 = unsafe { ctx.read_at(36).map_err(|_| 1u32)? };
    let length = (1u32 << order) * PAGE_SIZE as u32;

    // Always counted (cheap): bytes_read in per_token.csv needs this
    // regardless of --trace-pages.
    let bytes = BYTES_SINCE_START.get(0).copied().unwrap_or(0);
    let _ = BYTES_SINCE_START.set(0, bytes + length as u64, 0);

    if tracing_pages() {
        let pfn: u64 = unsafe { ctx.read_at(8).map_err(|_| 1u32)? };
        emit_page_event(index, length, KIND_PAGE_ADD, pfn);
    }
    Ok(0)
}

#[tracepoint]
pub fn mmap_fault(ctx: TracePointContext) -> u32 {
    match try_mmap_fault(ctx) {
        Ok(ret) => ret,
        Err(ret) => ret,
    }
}

// Fires on every fault through the generic file-mapping path, minor
// (page already cached) and major (page missing) alike. Not the same as
// major_faults, see KIND_MMAP_FAULT and real_major_fault below. Only
// used for the page_reads.csv trace, so skipped entirely when that is
// off: nothing in per_token.csv depends on this probe.
fn try_mmap_fault(ctx: TracePointContext) -> Result<u32, u32> {
    if !tracing_pages() {
        return Ok(0);
    }
    // Offsets come from:
    // sudo cat /sys/kernel/tracing/events/filemap/mm_filemap_fault/format
    // Different layout than add/delete: no pfn, no order (always one page).
    let i_ino: u64 = unsafe { ctx.read_at(8).map_err(|_| 1u32)? };
    let s_dev: u32 = unsafe { ctx.read_at(16).map_err(|_| 1u32)? };
    if !is_target_file(i_ino, s_dev) {
        return Ok(0);
    }
    let index: u64 = unsafe { ctx.read_at(24).map_err(|_| 1u32)? };
    emit_page_event(index, PAGE_SIZE as u32, KIND_MMAP_FAULT, 0);
    Ok(0)
}

// A real major fault: the fault found the page missing and had to block
// for a synchronous read. do_sync_mmap_readahead is only called on that
// path, confirmed against /proc/<pid>/stat's majflt counter (the
// mm_filemap_fault tracepoint alone measured ~3.5x too high).
// No file identity available here without deeper struct access, so this
// only filters by process, not by file. Good enough in practice: while
// recording, almost all of the target process's major faults are on the
// model mapping. Counted directly into FAULTS_SINCE_START. Never sent
// as its own ring buffer event, since there is no file offset to report
// and the count is all per_token.csv needs.
#[kprobe]
pub fn real_major_fault(_ctx: ProbeContext) -> u32 {
    let target_tgid = TARGET_TGID.get(0).copied().unwrap_or(0);
    if target_tgid == 0 {
        return 0;
    }
    let pid_tgid = bpf_get_current_pid_tgid();
    let tgid = (pid_tgid >> 32) as u32;
    if tgid != target_tgid {
        return 0;
    }

    let faults = FAULTS_SINCE_START.get(0).copied().unwrap_or(0);
    let _ = FAULTS_SINCE_START.set(0, faults + 1, 0);
    0
}

#[tracepoint]
pub fn page_evict(ctx: TracePointContext) -> u32 {
    match try_evict(ctx) {
        Ok(ret) => ret,
        Err(ret) => ret,
    }
}

// Only used for the page_reads.csv trace. Nothing in per_token.csv
// depends on evict counts, so this is skipped entirely when off.
fn try_evict(ctx: TracePointContext) -> Result<u32, u32> {
    if !tracing_pages() {
        return Ok(0);
    }
    // Offsets come from:
    // sudo cat /sys/kernel/tracing/events/filemap/mm_filemap_delete_from_page_cache/format
    // Same layout as add_to_page_cache, confirmed separately rather than assumed.
    let i_ino: u64 = unsafe { ctx.read_at(16).map_err(|_| 1u32)? };
    let s_dev: u32 = unsafe { ctx.read_at(32).map_err(|_| 1u32)? };
    if !is_target_file(i_ino, s_dev) {
        return Ok(0);
    }
    let index: u64 = unsafe { ctx.read_at(24).map_err(|_| 1u32)? };
    let order: u8 = unsafe { ctx.read_at(36).map_err(|_| 1u32)? };
    let pfn: u64 = unsafe { ctx.read_at(8).map_err(|_| 1u32)? };
    emit_page_event(index, (1u32 << order) * PAGE_SIZE as u32, KIND_PAGE_EVICT, pfn);
    Ok(0)
}

#[cfg(not(test))]
#[panic_handler]
fn panic(_info: &core::panic::PanicInfo) -> ! {
    loop {}
}

#[unsafe(link_section = "license")]
#[unsafe(no_mangle)]
static LICENSE: [u8; 13] = *b"Dual MIT/GPL\0";
