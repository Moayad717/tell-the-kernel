use std::io::{BufWriter, Write};
use std::num::NonZeroU32;

use aya::{
    maps::{Array, RingBuf},
    programs::{KProbe, TracePoint, UProbe, uprobe::UProbeScope},
};
use clap::Parser;
#[rustfmt::skip]
use log::debug;
use recorder_common::{
    Event, KIND_MMAP_FAULT, KIND_PAGE_ADD, KIND_PAGE_EVICT, KIND_TOKEN_END, KIND_TOKEN_START,
};
use tokio::signal;

const DECODE_SYMBOL: &str = "_ZN13llama_context6decodeERK15llama_batch_ext";

#[derive(Parser)]
struct Args {
    /// Process id of the model process to record. Find it with `pidof llama-completion`.
    #[arg(long)]
    pid: u32,

    /// Path to the model file being run (the .gguf), so page-cache events on
    /// any other file this process happens to touch are left out.
    #[arg(long)]
    model_file: String,

    /// Directory to write per_token.csv and page_reads.csv into. Matches
    /// docs/data-format.md. Pointing it at experiments/<experiment>/data/<run_id>/
    /// is the caller's job.
    #[arg(long, default_value = ".")]
    out_dir: String,

    /// Identifies this run in both CSVs' run_id column. Defaults to a
    /// timestamp + pid so ad hoc diagnostic runs do not collide.
    #[arg(long)]
    run_id: Option<String>,

    /// Write the full per-page trace (page_reads.csv.gz), not just
    /// per_token.csv's counts. Measured cost: about 2.25x slower decoding
    /// at a 60% cap, since every page touch then needs a ring buffer
    /// write on the model's own hot path. Off by default. Turn it on only
    /// when the exact page-by-page order is actually needed (e.g. for
    /// simulator calibration), not for an ordinary throughput-style run.
    #[arg(long)]
    trace_pages: bool,

    /// How many llama_decode calls at the start are llama.cpp's warm-up,
    /// not the prompt. llama-completion runs one warm-up call by default
    /// (an empty run of the graph before the prompt, timed out of its own
    /// perf print); pass 0 if the model was started with --no-warmup.
    /// Calls before this number are labelled `warmup`, the next one
    /// `prefill`, the rest `decode`.
    #[arg(long, default_value_t = 1)]
    warmup_calls: i64,

    /// Flush per_token.csv after every row instead of leaving it to
    /// BufWriter's own buffering (every ~160 rows in practice). Off by
    /// default: a plain flush() syscall per token is cheap, but no run's
    /// official speed number should depend on an extra write per token
    /// nobody asked for. Needed by anything that tails per_token.csv live,
    /// such as controller/dropbehind_watcher.c, which otherwise only sees
    /// new token boundaries in bursts (see research-log.md, ).
    #[arg(long)]
    live_flush: bool,
}

// The dynamic linker maps the real file (e.g. libllama.so.0.6.0), not the
// libllama.so.0 soname, so we find the exact path at runtime instead of
// guessing a version number.
fn find_libllama_path(pid: u32) -> anyhow::Result<String> {
    let maps = std::fs::read_to_string(format!("/proc/{pid}/maps"))?;
    for line in maps.lines() {
        if let Some(path) = line.split_whitespace().last() {
            if path.rsplit('/').next().unwrap_or("").starts_with("libllama.so") {
                return Ok(path.to_string());
            }
        }
    }
    anyhow::bail!(
        "libllama.so not found in /proc/{pid}/maps (is pid {pid} the llama.cpp process, and is it still running?)"
    )
}

// /proc/<pid>/maps reports the device as "major:minor" in hex, which is the
// kernel's own encoding and matches the tracepoint's raw s_dev field
// (major<<20 | minor). glibc's stat(2) st_dev uses a different encoding for
// userspace ABI compatibility, so it cannot be used here directly, even
// though it reports the same inode number.
fn find_model_dev_ino(pid: u32, model_file: &str) -> anyhow::Result<(u32, u64)> {
    let canonical = std::fs::canonicalize(model_file)?;
    let maps = std::fs::read_to_string(format!("/proc/{pid}/maps"))?;
    for line in maps.lines() {
        let tokens: Vec<&str> = line.split_whitespace().collect();
        let Some(path) = tokens.last() else { continue };
        if std::path::Path::new(path) != canonical {
            continue;
        }
        let dev_field = tokens.get(3).ok_or_else(|| anyhow::anyhow!("short maps line"))?;
        let (major_hex, minor_hex) = dev_field
            .split_once(':')
            .ok_or_else(|| anyhow::anyhow!("bad dev field {dev_field}"))?;
        let major = u32::from_str_radix(major_hex, 16)?;
        let minor = u32::from_str_radix(minor_hex, 16)?;
        let dev = (major << 20) | minor;
        let ino: u64 = tokens
            .get(4)
            .ok_or_else(|| anyhow::anyhow!("short maps line"))?
            .parse()?;
        return Ok((dev, ino));
    }
    anyhow::bail!("model file {model_file} not mapped in /proc/{pid}/maps yet")
}

// The target process's own start time, in nanoseconds on the same clock
// bpf_ktime_get_ns() uses (CLOCK_MONOTONIC/BOOTTIME-ish), so a later
// parser can line up timestamp_ns against it. /proc/<pid>/stat's comm
// field (2nd field) can itself contain spaces or parentheses, so this
// splits after the *last* ')' rather than on whitespace from the start.
fn target_start_ns(pid: u32) -> anyhow::Result<u64> {
    let stat = std::fs::read_to_string(format!("/proc/{pid}/stat"))?;
    let after_comm = stat.rsplit_once(')').map(|(_, rest)| rest).unwrap_or(&stat);
    let fields: Vec<&str> = after_comm.split_whitespace().collect();
    // Field 3 (state) is fields[0] here. Field 22 (starttime) is fields[19].
    let starttime_ticks: u64 = fields
        .get(19)
        .ok_or_else(|| anyhow::anyhow!("short /proc/{pid}/stat"))?
        .parse()?;
    let ticks_per_sec = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
    Ok(starttime_ticks * (1_000_000_000u64 / ticks_per_sec as u64))
}

// Best-effort: identifies which version of the recorder produced a run,
// for later reproducibility. "unknown" if git is unavailable, not a
// hard error, since the data itself is still valid either way. Appends
// "-dirty" when there are uncommitted changes under recorder/ itself.
//
// Scoped to recorder/ (CARGO_MANIFEST_DIR's parent, the workspace root),
// not the whole repo: this runs while still writing its own output into
// experiments/<EXPERIMENT>/data/, inside the same repo, which an unscoped `git
// status` would see as untracked changes and wrongly call dirty, even
// on a freshly committed recorder. Measured directly: a clean commit of
// recorder/ still reported -dirty until this was scoped.
fn recorder_commit() -> String {
    let manifest_dir = env!("CARGO_MANIFEST_DIR");
    let workspace_dir = std::path::Path::new(manifest_dir)
        .parent()
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_else(|| manifest_dir.to_string());
    let hash = std::process::Command::new("git")
        .args(["-C", &workspace_dir, "rev-parse", "--short", "HEAD"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .map(|s| s.trim().to_string());
    let Some(hash) = hash else {
        return "unknown".to_string();
    };
    let dirty = std::process::Command::new("git")
        .args(["-C", &workspace_dir, "status", "--porcelain", "--", "."])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| !o.stdout.is_empty())
        .unwrap_or(false);
    if dirty { format!("{hash}-dirty") } else { hash }
}

// Appends the fields docs/data-format.md section 5 asks for. Creates
// run_card.txt if the caller (e.g. the sweep script) has not already
// written one with the machine/kernel/model/cap fields.
fn write_run_card(
    out_dir: &str,
    trace_pages: bool,
    model_ino: u64,
    model_dev: u32,
    t0_ns: u64,
    dropped_events: u64,
    warmup_calls: i64,
) -> anyhow::Result<()> {
    let path = format!("{out_dir}/run_card.txt");
    let existed = std::path::Path::new(&path).exists();
    let mut f = std::fs::OpenOptions::new().create(true).append(true).open(&path)?;
    if !existed {
        writeln!(
            f,
            "# Recorder fields below (docs/data-format.md section 5). Machine, kernel,\n\
             # model, flags, cap, policy etc. are the caller's job to add separately."
        )?;
    }
    writeln!(f, "format_version:  1")?;
    writeln!(f, "recorder:        {}", recorder_commit())?;
    writeln!(f, "t0_ns:           {t0_ns}")?;
    writeln!(f, "model_inode:     {model_ino}")?;
    writeln!(f, "model_dev:       {model_dev}")?;
    writeln!(f, "page_size:       4096")?;
    writeln!(
        f,
        "trace_kinds:     {}",
        if trace_pages { "add mmap_fault evict" } else { "none" }
    )?;
    writeln!(f, "warmup_calls:    {warmup_calls}")?;
    writeln!(f, "timestamp_ns:    start")?;
    writeln!(f, "dropped_events:  {dropped_events}")?;
    Ok(())
}

// Which llama_decode call is warm-up, prompt or generated token. We do
// not inspect the batch itself, so this is an approximation: the first
// `warmup_calls` calls are llama.cpp's warm-up, the next is prefill,
// everything after is decode. Correct whenever the whole prompt fits in
// one call, true for the short prompts used so far. Revisit if a run
// ever needs a prompt longer than the batch size.
//
// Builds up to 9531cbe labelled call 0 `prefill`. It is the warm-up: on
// the TinyLlama run it ends before llama.cpp prints `generate:`, and call
// 1's 448 ms matches the `prompt eval time = 450.70 ms / 2 tokens` line.
fn phase_for_token(token_index: i64, warmup_calls: i64) -> &'static str {
    if token_index < warmup_calls {
        "warmup"
    } else if token_index == warmup_calls {
        "prefill"
    } else {
        "decode"
    }
}

// Reads one Event out of the raw bytes a RingBuf item hands back. The
// eBPF side writes `recorder_common::Event` directly (see recorder-ebpf),
// so the byte layout always matches as long as both sides build from the
// same recorder-common version.
fn parse_event(bytes: &[u8]) -> Option<Event> {
    if bytes.len() != size_of::<Event>() {
        eprintln!(
            "dropping malformed ring buffer item: got {} bytes, expected {}",
            bytes.len(),
            size_of::<Event>()
        );
        return None;
    }
    Some(unsafe { std::ptr::read_unaligned(bytes.as_ptr().cast()) })
}

// All CSV formatting and gzip compression happens on its own thread, fed
// by an unbounded channel, not inline in the async drain loop. Measured
// directly: with the writing inline, a tight cap under --trace-pages
// still dropped millions of events even after enlarging the ring buffer
// and switching to a faster compression level, because draining the
// kernel ring buffer was itself blocked on file I/O and compression.
// An unbounded channel means the sending side (drain, on the model's own
// hot path indirectly, needs to be fast) never blocks on this thread
// being slower, at the cost of memory if it falls behind, not dropped
// data.
fn spawn_writer(
    out_dir: String,
    run_id: String,
    trace_pages: bool,
    warmup_calls: i64,
    live_flush: bool,
    rx: std::sync::mpsc::Receiver<Event>,
) -> std::thread::JoinHandle<anyhow::Result<()>> {
    std::thread::spawn(move || -> anyhow::Result<()> {
        let mut per_token =
            BufWriter::new(std::fs::File::create(format!("{out_dir}/per_token.csv"))?);
        writeln!(
            per_token,
            "run_id,token_index,timestamp_ns,latency_ns,major_faults,bytes_read,phase"
        )?;
        // Gzipped per docs/data-format.md: an uncompressed run produces
        // gigabytes within minutes even for TinyLlama (measured: ~2 GB
        // from one 2-minute capped run). Only created with --trace-pages:
        // without it, nothing is ever written to page_reads.csv.gz (see
        // TRACE_PAGES in recorder-ebpf), so there is no point opening it.
        let mut page_reads = if trace_pages {
            let mut w = BufWriter::new(flate2::write::GzEncoder::new(
                std::fs::File::create(format!("{out_dir}/page_reads.csv.gz"))?,
                flate2::Compression::fast(),
            ));
            writeln!(
                w,
                "run_id,timestamp_ns,token_index,file_offset,length,tid,kind,phase,pfn"
            )?;
            Some(w)
        } else {
            None
        };

        // Assumes one thread drives decode calls (true for llama-completion,
        // confirmed: only the main generation thread ever hit the uprobe).
        let mut token_start_ns: u64 = 0;

        for event in rx {
            match event.kind {
                KIND_TOKEN_START => {
                    token_start_ns = event.timestamp_ns;
                }
                KIND_TOKEN_END => {
                    // bytes_read and major_faults come straight from the
                    // kernel's own running counters (see BYTES_SINCE_START/
                    // FAULTS_SINCE_START in recorder-ebpf), not from
                    // summing page events here, so these are correct
                    // whether or not --trace-pages is on.
                    //
                    // timestamp_ns is docs/data-format.md's "start of the
                    // call" (it defines the call as ending at
                    // timestamp_ns + latency_ns), so this writes
                    // token_start_ns, not event.timestamp_ns (that is this
                    // same call's end time, from the uretprobe).
                    let latency_ns = event.timestamp_ns.saturating_sub(token_start_ns);
                    writeln!(
                        per_token,
                        "{},{},{},{},{},{},{}",
                        run_id,
                        event.token_index,
                        token_start_ns,
                        latency_ns,
                        event.major_faults,
                        event.bytes_read,
                        phase_for_token(event.token_index, warmup_calls)
                    )?;
                    if live_flush {
                        per_token.flush()?;
                    }
                }
                KIND_PAGE_ADD | KIND_MMAP_FAULT | KIND_PAGE_EVICT => {
                    // Only ever sent with --trace-pages on (recorder-ebpf
                    // skips these entirely otherwise), but guard anyway.
                    let Some(page_reads) = page_reads.as_mut() else {
                        continue;
                    };
                    let kind_str = match event.kind {
                        KIND_PAGE_ADD => "add",
                        KIND_MMAP_FAULT => "mmap_fault",
                        _ => "evict",
                    };
                    let phase = if event.token_index == -1 {
                        "load"
                    } else {
                        phase_for_token(event.token_index, warmup_calls)
                    };
                    writeln!(
                        page_reads,
                        "{},{},{},{},{},{},{},{},{}",
                        run_id,
                        event.timestamp_ns,
                        event.token_index,
                        event.file_offset,
                        event.length,
                        event.tid,
                        kind_str,
                        phase,
                        event.pfn
                    )?;
                }
                other => eprintln!("unknown event kind {other}"),
            }
        }

        per_token.flush()?;
        // flush() alone is not enough for gzip: finish() writes the
        // trailing CRC/size footer the format needs, so the .gz is only
        // valid once this runs. into_inner() first drains BufWriter's
        // own buffer into the encoder.
        if let Some(page_reads) = page_reads {
            page_reads
                .into_inner()
                .map_err(|e| anyhow::anyhow!("failed to flush page_reads.csv.gz: {e}"))?
                .finish()?;
        }
        Ok(())
    })
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args = Args::parse();
    env_logger::init();

    // Bump the memlock rlimit. This is needed for older kernels that don't use the
    // new memcg based accounting, see https://lwn.net/Articles/837122/
    let rlim = libc::rlimit {
        rlim_cur: libc::RLIM_INFINITY,
        rlim_max: libc::RLIM_INFINITY,
    };
    let ret = unsafe { libc::setrlimit(libc::RLIMIT_MEMLOCK, &rlim) };
    if ret != 0 {
        debug!("remove limit on locked memory failed, ret is: {ret}");
    }

    // This will include your eBPF object file as raw bytes at compile-time and load it at
    // runtime. This approach is recommended for most real-world use cases. If you would
    // like to specify the eBPF program at runtime rather than at compile-time, you can
    // reach for `Bpf::load_file` instead.
    let mut ebpf = aya::Ebpf::load(aya::include_bytes_aligned!(concat!(
        env!("OUT_DIR"),
        "/recorder"
    )))?;

    let mut target_tgid: Array<_, u32> = Array::try_from(ebpf.map_mut("TARGET_TGID").unwrap())?;
    target_tgid.set(0, args.pid, 0)?;

    let (model_dev, model_ino) = find_model_dev_ino(args.pid, &args.model_file)?;
    let mut target_ino: Array<_, u64> = Array::try_from(ebpf.map_mut("TARGET_INO").unwrap())?;
    target_ino.set(0, model_ino, 0)?;
    let mut target_dev: Array<_, u32> = Array::try_from(ebpf.map_mut("TARGET_DEV").unwrap())?;
    target_dev.set(0, model_dev, 0)?;
    println!(
        "model file {}: ino={} dev={}",
        args.model_file, model_ino, model_dev
    );

    let mut trace_pages: Array<_, u32> = Array::try_from(ebpf.map_mut("TRACE_PAGES").unwrap())?;
    trace_pages.set(0, if args.trace_pages { 1 } else { 0 }, 0)?;

    // Pin BYTES_SINCE_START so a separate process (controller/
    // dropbehind_watcher.c) can read the live running count directly via
    // bpf_obj_get + BPF_MAP_LOOKUP_ELEM, not just the once-per-token value
    // already written to per_token.csv. Same already-free counter
    // (recorder-ebpf/src/main.rs increments it on every real page add, 0%
    // measured overhead), just also exposed continuously instead of only
    // at token boundaries, replacing a time-based position guess with a
    // real count (research-log.md, 2026-10-30). Keyed by pid so concurrent or
    // sequential runs never collide on the pinned path; any stale pin from
    // a prior crashed run is removed first, since pin() fails if the path
    // already exists.
    let bytes_pin_path = format!("/sys/fs/bpf/pinwheel_bytes_{}", args.pid);
    let _ = std::fs::remove_file(&bytes_pin_path);
    ebpf.map("BYTES_SINCE_START")
        .expect("BYTES_SINCE_START map must exist")
        .pin(&bytes_pin_path)
        .map_err(|e| anyhow::anyhow!("failed to pin BYTES_SINCE_START at {bytes_pin_path}: {e}"))?;

    let t0_ns = target_start_ns(args.pid)?;

    let program: &mut TracePoint = ebpf.program_mut("recorder").unwrap().try_into()?;
    program.load()?;
    program.attach("filemap", "mm_filemap_add_to_page_cache")?;

    let mmap_fault: &mut TracePoint = ebpf.program_mut("mmap_fault").unwrap().try_into()?;
    mmap_fault.load()?;
    mmap_fault.attach("filemap", "mm_filemap_fault")?;

    let page_evict: &mut TracePoint = ebpf.program_mut("page_evict").unwrap().try_into()?;
    page_evict.load()?;
    page_evict.attach("filemap", "mm_filemap_delete_from_page_cache")?;

    // Fires only when a fault found the page missing and blocked for a
    // synchronous read: the real definition of a major fault. Checked
    // against /proc/<pid>/stat's majflt counter. mm_filemap_fault alone
    // (above) counts minor faults too and measured ~3.5x too high.
    let real_major_fault: &mut KProbe =
        ebpf.program_mut("real_major_fault").unwrap().try_into()?;
    real_major_fault.load()?;
    real_major_fault.attach("do_sync_mmap_readahead", 0)?;

    let pid = NonZeroU32::new(args.pid).expect("pid must not be 0");
    let libllama_path = find_libllama_path(args.pid)?;
    println!("found libllama at {libllama_path}");
    // llama_decode (the public C wrapper) is never actually called by
    // llama-completion. Confirmed with bpftrace: the real per-token call
    // is llama_context::decode(const llama_batch_ext&).
    let token_boundary: &mut UProbe = ebpf.program_mut("token_boundary").unwrap().try_into()?;
    token_boundary.load()?;
    token_boundary.attach(DECODE_SYMBOL, &libllama_path, UProbeScope::OneProcess(pid))?;

    let token_boundary_end: &mut UProbe =
        ebpf.program_mut("token_boundary_end").unwrap().try_into()?;
    token_boundary_end.load()?;
    token_boundary_end.attach(DECODE_SYMBOL, &libllama_path, UProbeScope::OneProcess(pid))?;

    // take_map (not map_mut) gives an owned map, independent of ebpf's own
    // lifetime, which AsyncFd requires ('static). ebpf must still be kept
    // alive separately for the probes to stay loaded and attached.
    let ring_buf = RingBuf::try_from(ebpf.take_map("EVENTS").unwrap())?;
    // SAFETY: ring_buf owns its file descriptor, which stays open and
    // unchanged while this AsyncFd owns it.
    let mut poll =
        unsafe { tokio::io::unix::AsyncFd::register_with_interest(ring_buf, tokio::io::Interest::READABLE) }?;

    let run_id = args
        .run_id
        .unwrap_or_else(|| {
            let secs = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs();
            format!("{secs}_{}", args.pid)
        });
    std::fs::create_dir_all(&args.out_dir)?;
    println!(
        "writing {}/per_token.csv{}, run_id={}",
        args.out_dir,
        if args.trace_pages {
            format!(" and {}/page_reads.csv.gz", args.out_dir)
        } else {
            String::new()
        },
        run_id
    );

    let (tx, rx) = std::sync::mpsc::channel::<Event>();
    let writer = spawn_writer(
        args.out_dir.clone(),
        run_id.clone(),
        args.trace_pages,
        args.warmup_calls,
        args.live_flush,
        rx,
    );

    // BPF ring buffers can skip the "data available" wakeup if the kernel
    // thinks the reader is already caught up. Relying only on that signal
    // can then block forever once the source process (and its probes) are
    // gone for good, with real unread data still sitting in the buffer.
    // This timer drains the buffer opportunistically too, independent of
    // that notification.
    let mut fallback_tick = tokio::time::interval(std::time::Duration::from_millis(200));

    // Just forwards events to the writer thread (spawn_writer above),
    // nothing else: no file I/O or compression here, so draining the
    // kernel ring buffer is never blocked on how fast that thread is.
    let drain = |ring_buf: &mut RingBuf<aya::maps::MapData>| -> anyhow::Result<()> {
        while let Some(item) = ring_buf.next() {
            let Some(event) = parse_event(&item) else {
                continue;
            };
            if tx.send(event).is_err() {
                anyhow::bail!("writer thread is gone");
            }
        }
        Ok(())
    };

    println!(
        "Recording tgid {}. Waiting for Ctrl-C (exits on its own once that process exits)...",
        args.pid
    );
    let target_proc = format!("/proc/{}", args.pid);
    let mut ctrl_c = Box::pin(signal::ctrl_c());
    loop {
        tokio::select! {
            res = &mut ctrl_c => {
                res?;
                break;
            }
            guard = poll.readable_mut() => {
                let mut guard = guard?;
                drain(guard.get_inner_mut())?;
                guard.clear_ready();
            }
            _ = fallback_tick.tick() => {
                drain(poll.get_mut())?;
                // Scripted runs cannot send Ctrl-C reliably (sudo does
                // not forward signals to a backgrounded child outside a
                // real terminal). Once the target process is gone for
                // good, there is nothing left to wait for.
                if !std::path::Path::new(&target_proc).exists() {
                    println!("tgid {} has exited, finishing up", args.pid);
                    break;
                }
            }
        }
    }
    // Final drain: whatever arrived since the last tick.
    drain(poll.get_mut())?;
    // Dropping tx closes the channel. The writer thread's `for event in
    // rx` loop ends once it has drained everything already sent, then
    // flushes and finishes the files; join waits for exactly that.
    drop(tx);
    writer
        .join()
        .map_err(|_| anyhow::anyhow!("writer thread panicked"))??;

    let dropped_events: Array<_, u64> = Array::try_from(ebpf.map_mut("DROPPED_EVENTS").unwrap())?;
    let dropped = dropped_events.get(&0, 0)?;
    if dropped > 0 {
        eprintln!(
            "WARNING: {dropped} events were dropped (ring buffer full) and are missing from the CSVs"
        );
    } else {
        println!("dropped_events: 0");
    }

    write_run_card(
        &args.out_dir,
        args.trace_pages,
        model_ino,
        model_dev,
        t0_ns,
        dropped,
        args.warmup_calls,
    )?;
    println!("wrote {}/run_card.txt", args.out_dir);

    let _ = std::fs::remove_file(&bytes_pin_path);
    println!("Exiting...");

    Ok(())
}
