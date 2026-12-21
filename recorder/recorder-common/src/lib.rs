#![no_std]

// Sent from the eBPF side to userspace over a RingBuf. One struct covers
// both page-cache events and token start/end markers so there is only one
// ring buffer and one reader loop. Userspace splits them back out by kind.
//
// bytes_read and major_faults are only meaningful on KIND_TOKEN_END: they
// come from in-kernel counters (see BYTES_SINCE_START/FAULTS_SINCE_START
// in recorder-ebpf), not from a ring buffer event per page/fault. Measured
// overhead of one ring buffer write per page touch: about 2.25x slower
// decoding at a 60% cap (2.41 vs 1.07 tok/s on TinyLlama). Counting in the
// kernel and only emitting a full per-page event when --trace-pages is on
// keeps per_token.csv's numbers cheap and always-on.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Event {
    pub kind: u8,
    pub tid: u32,
    pub timestamp_ns: u64,
    // -1 before the first decode call has started (model load).
    pub token_index: i64,
    // Page events only: byte offset and length in the model file.
    // 0 for token start/end events.
    pub file_offset: u64,
    pub length: u32,
    // KIND_TOKEN_END only. 0 on every other kind.
    pub bytes_read: u64,
    pub major_faults: u64,
    // KIND_PAGE_ADD and KIND_PAGE_EVICT only. 0 on every other kind.
    // Physical page frame number, straight from the tracepoint (both
    // mm_filemap_add_to_page_cache and mm_filemap_delete_from_page_cache
    // carry it at the same offset). Lets a page be placed in a memory
    // zone (docs/setup.md) without guessing from file_offset.
    pub pfn: u64,
}

pub const KIND_PAGE_ADD: u8 = 0;
pub const KIND_TOKEN_START: u8 = 1;
pub const KIND_TOKEN_END: u8 = 2;
// From tracepoint:filemap:mm_filemap_fault, which fires on every fault
// handled by the generic file-mapping fault path, minor (page already
// cached) and major (page missing, needs disk) alike. Not major_faults.
// Only emitted when --trace-pages is on.
pub const KIND_MMAP_FAULT: u8 = 3;
// Only emitted when --trace-pages is on.
pub const KIND_PAGE_EVICT: u8 = 4;
// Real major faults (kprobe:do_sync_mmap_readahead) are never sent as
// their own event: there is no file offset to report, so they are only
// ever useful as a count, which KIND_TOKEN_END's major_faults already
// carries. See docs/data-format.md.
