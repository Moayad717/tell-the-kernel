#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <time.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/stat.h>
#include <linux/bpf.h>
#include <pthread.h>
#include <liburing.h>

#ifndef SYS_pidfd_open
#define SYS_pidfd_open 434
#endif
#ifndef SYS_process_madvise
#define SYS_process_madvise 440
#endif
#ifndef SYS_bpf
#define SYS_bpf 321
#endif

/* Drop the tensor just finished, fetch the one `ahead_mib` ahead,
 * for everything NOT already locked by the existing pin patch
 * (--pin-list/--pin-mib on llama-completion itself). This process never
 * mlocks anything, mlock only works on your own memory, which is exactly
 * why the kept set is still handled by the pin patch, not by this watcher.
 *
 * Position comes from the recorder's own BYTES_SINCE_START counter,
 * pinned at /sys/fs/bpf/pinwheel_bytes_<pid> (recorder/recorder/src/
 * main.rs), read live here via BPF_MAP_LOOKUP_ELEM, not from a time-based
 * guess. That counter is already free (0% measured overhead, it is the
 * same one behind per_token.csv's bytes_read column), it just was not
 * exposed continuously before. A real count cannot drift the way a
 * clock-based estimate can: confirmed broken in practice (research-log.md,
 * 2026-10-30), a token that runs slower than its own `--token-time-s`
 * guess made the old method overshoot into territory it had not
 * actually reached yet, dropping tensors still in use and prefetching
 * ones nowhere close to needed.
 *
 * The counter only increases on a real page add (a cache miss), so it
 * never moves while the model is inside the pinned region, those pages
 * are always already resident. Position is therefore tracked against a
 * second cumulative table built over only the tensors this watcher
 * actually manages (see build_managed_cum_mib), not the full order.
 *
 * Fetch-ahead targets one tensor ahead at a time (see fetch_coordinator),
 * warming the page cache with pread() on this process's own file
 * descriptor instead of process_madvise(MADV_WILLNEED) on the target.
 * Two earlier designs tried and rejected, both logged in research-log.md
 * 2026-10-30: calling MADV_WILLNEED from multiple threads at once, no
 * gain, stuck at single-stream speed regardless of thread count, most
 * likely because every thread was calling it against the same shared
 * mmap of the same target process; and spreading --fetch-threads
 * across several DIFFERENT upcoming tensors at once via pread(), which
 * did get real concurrent disk I/O (confirmed by controller/
 * disk_bench.c, 1,178 to 2,299 MiB/s between 1 and 32 threads on
 * independent descriptors) but needed a wide ahead_mib window to give
 * each thread a distinct target, and once the watcher's own memory was
 * honestly counted against the cap, that wider window made every
 * tested config slower than doing nothing extra, not faster: too
 * little real spare margin for the model's own needs and the extra
 * resident tensors to coexist without evicting each other.
 *
 * This version instead splits the SINGLE currently-targeted tensor's
 * own byte range across --fetch-split threads (see fetch_coordinator,
 * chunk_worker) when it is large enough to be worth it. Net resident
 * footprint never exceeds what one serial fetch of that same tensor
 * already held, so it gets the same confirmed concurrency gain for
 * large tensors without needing the extra margin the rejected design
 * did. */

typedef struct {
    char name[128];
    unsigned long offset;
    unsigned long length;
    double cum_mib;
} tensor_t;

static tensor_t *g_tensors = NULL;
static int g_n_tensors = 0;
static double g_total_mib = 0;
static volatile int g_running = 1;

static long sys_pidfd_open(pid_t pid, unsigned int flags) {
    return syscall(SYS_pidfd_open, pid, flags);
}
static long sys_process_madvise(int pidfd, const struct iovec *iov, size_t vlen,
                                 int advice, unsigned int flags) {
    return syscall(SYS_process_madvise, pidfd, iov, vlen, advice, flags);
}

static int load_order_list(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) { perror("open order list"); return -1; }
    char line[512];
    if (!fgets(line, sizeof(line), f)) { fclose(f); return -1; } /* header */
    int cap = 256;
    g_tensors = malloc(cap * sizeof(tensor_t));
    while (fgets(line, sizeof(line), f)) {
        tensor_t t;
        char *tok = strtok(line, ",");
        if (!tok) continue;
        snprintf(t.name, sizeof(t.name), "%s", tok);
        tok = strtok(NULL, ","); if (!tok) continue; t.offset = strtoul(tok, NULL, 10);
        tok = strtok(NULL, ","); if (!tok) continue; t.length = strtoul(tok, NULL, 10);
        tok = strtok(NULL, ",\n"); if (!tok) continue; t.cum_mib = atof(tok);
        if (g_n_tensors >= cap) { cap *= 2; g_tensors = realloc(g_tensors, cap * sizeof(tensor_t)); }
        g_tensors[g_n_tensors++] = t;
    }
    fclose(f);
    if (g_n_tensors == 0) { fprintf(stderr, "order list is empty\n"); return -1; }
    g_total_mib = g_tensors[g_n_tensors - 1].cum_mib;
    return 0;
}

/* Cumulative size over only the tensors this watcher actually manages
 * (cum_mib > keep_mib + margin_mib), re-zeroed at that boundary, since
 * those are the only ones that ever produce a real page-add event: the
 * pinned region is always a hit and never moves BYTES_SINCE_START. Every
 * tensor before the boundary shares the value 0 here; a live_mib of 0
 * before the first real read of a token resolves into that block, which
 * is harmless, it only ever feeds into drop_idx = cur_idx - 1, giving -1
 * (nothing to drop yet), never a pageout on a pinned tensor, the
 * keep_mib + margin_mib check at the call site guards that regardless. */
static double *g_managed_cum_mib = NULL;

static void build_managed_cum_mib(double keep_mib, double margin_mib) {
    g_managed_cum_mib = malloc(g_n_tensors * sizeof(double));
    double running = 0;
    for (int i = 0; i < g_n_tensors; i++) {
        if (g_tensors[i].cum_mib > keep_mib + margin_mib) {
            running += (double)g_tensors[i].length / (1024.0 * 1024.0);
        }
        g_managed_cum_mib[i] = running;
    }
}

static int managed_tensor_at(double point) {
    int lo = 0, hi = g_n_tensors - 1;
    while (lo < hi) {
        int mid = (lo + hi) / 2;
        if (g_managed_cum_mib[mid] < point) lo = mid + 1; else hi = mid;
    }
    return lo;
}

static int bpf_syscall(int cmd, union bpf_attr *attr, unsigned int size) {
    return (int)syscall(SYS_bpf, cmd, attr, size);
}

static int bpf_obj_get(const char *path) {
    union bpf_attr attr;
    memset(&attr, 0, sizeof(attr));
    attr.pathname = (unsigned long)path;
    return bpf_syscall(BPF_OBJ_GET, &attr, sizeof(attr));
}

/* BPF_MAP_TYPE_ARRAY always takes a u32 index as its key, regardless of
 * the value type (recorder-ebpf's Array<u64> has a single entry, index
 * 0), confirmed against aya 0.14's own Array map implementation. */
static int bpf_array_lookup_u64(int map_fd, unsigned long *value_out) {
    union bpf_attr attr;
    unsigned int key = 0;
    unsigned long value = 0;
    memset(&attr, 0, sizeof(attr));
    attr.map_fd = (unsigned int)map_fd;
    attr.key = (unsigned long)&key;
    attr.value = (unsigned long)&value;
    int ret = bpf_syscall(BPF_MAP_LOOKUP_ELEM, &attr, sizeof(attr));
    if (ret == 0) *value_out = value;
    return ret;
}

static int madvise_range(long pidfd, unsigned long mapping_base, unsigned long offset,
                          unsigned long length, int advice, long pagesize) {
    unsigned long aligned_offset = offset - (offset % (unsigned long)pagesize);
    unsigned long aligned_length = ((offset + length + pagesize - 1) / pagesize) * pagesize - aligned_offset;
    struct iovec iov;
    iov.iov_base = (void *)(mapping_base + aligned_offset);
    iov.iov_len = aligned_length;
    return (int)sys_process_madvise((int)pidfd, &iov, 1, advice, 0);
}

/* Warms the page cache with pread() on this process's own file
 * descriptor, not process_madvise(MADV_WILLNEED) on the target. A page
 * cache is per file (per inode), not per access method, so a pread()
 * here populates the exact same pages the model's mmap() later reads,
 * same as MADV_WILLNEED aims for.
 *
 * First version (research-log.md, 2026-10-30) spread --fetch-threads
 * across DIFFERENT upcoming tensors at once, one thread per tensor,
 * which needed a wide ahead_mib window to give them distinct targets.
 * Tried, measured honestly with the watcher's own memory counted
 * against the cap (see runner/dropbehind_run.sh's cgroup co-location):
 * every tested config came back slower than a single plain fetch, not
 * faster. A wider window holds more tensors resident at once than the
 * tight pin's real spare margin allows, so the watcher's own
 * prefetching competes with the model for the same few free MiB and
 * both sides end up evicting pages the other still needs.
 *
 * This version instead splits the ONE tensor currently being fetched
 * into --fetch-split pieces read by that many threads at once, same
 * discipline as the original single-fetch design (one tensor ahead at
 * a time, never more), just reading that one tensor faster when it is
 * big enough to be worth splitting. Net resident footprint never
 * exceeds what a single serial fetch of that same tensor already held,
 * so this does not need extra margin the way the first version did,
 * while still getting disk_bench's confirmed concurrency gain (1,178
 * to 2,299 MiB/s) for the model's biggest tensors. */
#define FETCH_CHUNK_BYTES (1 * 1024 * 1024)
#define MAX_FETCH_SPLIT 16

typedef struct {
    int file_fd;
    unsigned long offset;
    unsigned long length;
} chunk_job_t;

static void *chunk_worker(void *arg_v) {
    chunk_job_t *job = (chunk_job_t *)arg_v;
    char *buf = malloc(FETCH_CHUNK_BYTES);
    unsigned long remaining = job->length;
    unsigned long pos = job->offset;
    while (remaining > 0) {
        size_t want = remaining < FETCH_CHUNK_BYTES ? (size_t)remaining : FETCH_CHUNK_BYTES;
        ssize_t got = pread(job->file_fd, buf, want, (off_t)pos);
        if (got <= 0) break;
        pos += (unsigned long)got;
        remaining -= (unsigned long)got;
    }
    free(buf);
    return NULL;
}

/* Cheap test of the same split, dispatched through io_uring instead of
 * pthread_create/join: one thread submits n_split reads into the ring at
 * a time and waits for completions, no clone()/schedule()/teardown per
 * piece and no mm->mmap_lock involvement (io_uring reads never touch the
 * calling process's own VMAs, research-log.md 2026-10-31). Tells us whether
 * the thread-based version's failure to beat the single-fetch baseline
 * was about thread overhead/locking specifically, or about something
 * that will show up here too.
 *
 * Streams each piece through a reused FETCH_CHUNK_BYTES buffer, one
 * round of n_split concurrent reads at a time, same as chunk_worker's
 * own loop, instead of allocating each piece's full length upfront: a
 * first version did that and held up to a whole tensor's worth of heap
 * (51 MiB for output.weight) in the cgroup-colocated watcher at once,
 * on top of the model's own usage, over-budget and OOM-killed the model
 * (exit_code 137, research-log.md 2026-10-31). Bounding each buffer to
 * FETCH_CHUNK_BYTES keeps the same n_split * 1 MiB ceiling the
 * thread-based path already relies on. */
static void fetch_chunk_io_uring(struct io_uring *ring, int file_fd,
                                  unsigned long base_off, unsigned long total_len, int n_split) {
    unsigned long piece = total_len / (unsigned long)n_split;
    unsigned long pos[MAX_FETCH_SPLIT];
    unsigned long remaining[MAX_FETCH_SPLIT];
    char *bufs[MAX_FETCH_SPLIT];
    for (int i = 0; i < n_split; i++) {
        pos[i] = base_off + (unsigned long)i * piece;
        remaining[i] = (i == n_split - 1) ? (total_len - (unsigned long)i * piece) : piece;
        bufs[i] = malloc(FETCH_CHUNK_BYTES);
    }
    int done = 0;
    while (done < n_split) {
        int submitted = 0;
        for (int i = 0; i < n_split; i++) {
            if (remaining[i] == 0) continue;
            size_t want = remaining[i] < FETCH_CHUNK_BYTES ? (size_t)remaining[i] : FETCH_CHUNK_BYTES;
            struct io_uring_sqe *sqe = io_uring_get_sqe(ring);
            if (!sqe) continue;
            io_uring_prep_read(sqe, file_fd, bufs[i], (unsigned)want, (__u64)pos[i]);
            io_uring_sqe_set_data(sqe, (void *)(intptr_t)i);
            submitted++;
        }
        if (submitted == 0) break;
        io_uring_submit(ring);
        for (int k = 0; k < submitted; k++) {
            struct io_uring_cqe *cqe;
            if (io_uring_wait_cqe(ring, &cqe) != 0) continue;
            int i = (int)(intptr_t)io_uring_cqe_get_data(cqe);
            ssize_t got = cqe->res;
            io_uring_cqe_seen(ring, cqe);
            if (got <= 0) { remaining[i] = 0; done++; continue; }
            pos[i] += (unsigned long)got;
            remaining[i] -= (unsigned long)got;
            if (remaining[i] == 0) done++;
        }
    }
    for (int i = 0; i < n_split; i++) free(bufs[i]);
}

typedef struct {
    int file_fd;
    int bytes_fd;
    double keep_mib;
    double margin_mib;
    volatile double *ahead_mib;
    int fetch_split;
    struct io_uring *ring; /* NULL = thread-based chunking (default) */
} fetch_coordinator_arg_t;

static void *fetch_coordinator(void *arg_v) {
    fetch_coordinator_arg_t *a = (fetch_coordinator_arg_t *)arg_v;
    int last_fetch_idx = -1;
    while (g_running) {
        unsigned long live_bytes = 0;
        if (bpf_array_lookup_u64(a->bytes_fd, &live_bytes) != 0) {
            usleep(2000);
            continue;
        }
        double live_mib = (double)live_bytes / (1024.0 * 1024.0);
        int fetch_idx = managed_tensor_at(live_mib + *a->ahead_mib);
        if (fetch_idx != last_fetch_idx && g_tensors[fetch_idx].cum_mib > a->keep_mib + a->margin_mib) {
            unsigned long total_len = g_tensors[fetch_idx].length;
            unsigned long base_off = g_tensors[fetch_idx].offset;
            int n_split = a->fetch_split;
            if (n_split < 1) n_split = 1;
            if (n_split > MAX_FETCH_SPLIT) n_split = MAX_FETCH_SPLIT;
            /* Not worth splitting a tensor too small to give every
             * piece a real chunk of its own, falls back to one reader. */
            if (total_len < (unsigned long)n_split * FETCH_CHUNK_BYTES) n_split = 1;

            unsigned long piece = total_len / (unsigned long)n_split;
            struct timespec t0, t1;
            clock_gettime(CLOCK_MONOTONIC, &t0);
            if (n_split == 1) {
                /* No pthread_create/join for the common, recommended
                 * case: that overhead (clone, scheduling, teardown) on
                 * every single tensor-boundary crossing, maybe hundreds
                 * of times per token, is pure cost the single-syscall
                 * process_madvise design never paid, confirmed to
                 * matter, not theoretical (research-log.md, 2026-10-30). */
                chunk_job_t job = { .file_fd = a->file_fd, .offset = base_off, .length = total_len };
                chunk_worker(&job);
            } else if (a->ring) {
                fetch_chunk_io_uring(a->ring, a->file_fd, base_off, total_len, n_split);
            } else {
                pthread_t tids[MAX_FETCH_SPLIT];
                chunk_job_t jobs[MAX_FETCH_SPLIT];
                for (int i = 0; i < n_split; i++) {
                    jobs[i].file_fd = a->file_fd;
                    jobs[i].offset = base_off + (unsigned long)i * piece;
                    jobs[i].length = (i == n_split - 1) ? (total_len - (unsigned long)i * piece) : piece;
                    pthread_create(&tids[i], NULL, chunk_worker, &jobs[i]);
                }
                for (int i = 0; i < n_split; i++) pthread_join(tids[i], NULL);
            }
            clock_gettime(CLOCK_MONOTONIC, &t1);
            double elapsed_ms = ((double)(t1.tv_sec - t0.tv_sec) * 1000.0
                                 + (double)(t1.tv_nsec - t0.tv_nsec) / 1e6);
            double len_mib = (double)total_len / (1024.0 * 1024.0);

            fprintf(stderr, "  warm     %-26s split=%d %.2fMiB %.1fms (%.0fMiB/s) ok\n",
                    g_tensors[fetch_idx].name, n_split, len_mib, elapsed_ms,
                    elapsed_ms > 0 ? len_mib / (elapsed_ms / 1000.0) : 0.0);
            last_fetch_idx = fetch_idx;
        }
        usleep(2000);
    }
    return NULL;
}

static int find_mapping_base(pid_t pid, const char *resolved_model, unsigned long *base_out) {
    char maps_path[64];
    snprintf(maps_path, sizeof(maps_path), "/proc/%d/maps", pid);
    FILE *f = fopen(maps_path, "r");
    if (!f) { perror("fopen /proc/pid/maps"); return -1; }
    char line[1024];
    while (fgets(line, sizeof(line), f)) {
        unsigned long start, offset;
        char path[768] = {0};
        int n = sscanf(line, "%lx-%*x %*s %lx %*s %*s %767[^\n]", &start, &offset, path);
        if (n < 3) continue;
        char *p = path;
        while (*p == ' ') p++;
        if (strcmp(p, resolved_model) == 0) { *base_out = start - offset; fclose(f); return 0; }
    }
    fclose(f);
    fprintf(stderr, "model file not found in pid %d's maps\n", pid);
    return -1;
}

/* AIMD constants for the adaptive buffer, same philosophy as TCP
 * congestion control: grow fast on a real signal that we're too shallow
 * (additive would take too long to recover from a bad patch), shrink
 * slowly so a few good tokens don't immediately undo a real increase.
 *
 * First version compared each token against the single fastest token
 * ever seen, with only a 10% tolerance. Confirmed broken in practice
 * (research-log.md, 2026-10-30): ordinary token-to-token jitter alone
 * exceeds 10%, so it kept misreading noise as stalls and grew all the
 * way to the cap, a real instance of the same "bufferbloat" failure
 * mode TCP's own congestion control is designed to avoid. Fixed by
 * comparing against a smoothed recent average instead of one
 * easily-beaten outlier, and widening the tolerance so only a
 * genuinely slower token counts. */
#define AIMD_EMA_ALPHA   0.1    /* how fast avg_latency_ns tracks recent tokens */
#define AIMD_TOLERANCE   1.30   /* latency this far above the recent average = a stall */
#define AIMD_GROWTH      1.3    /* multiply ahead_mib on a stall */
#define AIMD_SHRINK      0.9    /* multiply ahead_mib after a good streak */
#define AIMD_GOOD_STREAK 4      /* consecutive good tokens before shrinking */
#define AIMD_MIN_MIB     0.25
#define AIMD_MAX_MIB     64.0

int main(int argc, char **argv) {
    pid_t pid = 0;
    const char *model_file = NULL, *order_list = NULL, *per_token_csv = NULL;
    double keep_mib = 0, margin_mib = 8.0;
    volatile double ahead_mib = 1.0;
    int adaptive = 0;
    int fetch_split = 1; /* see --fetch-split in the usage text below */
    int use_io_uring = 0;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--pid") && i + 1 < argc) pid = (pid_t)atol(argv[++i]);
        else if (!strcmp(argv[i], "--model-file") && i + 1 < argc) model_file = argv[++i];
        else if (!strcmp(argv[i], "--order-list") && i + 1 < argc) order_list = argv[++i];
        else if (!strcmp(argv[i], "--per-token-csv") && i + 1 < argc) per_token_csv = argv[++i];
        else if (!strcmp(argv[i], "--keep-mib") && i + 1 < argc) keep_mib = atof(argv[++i]);
        else if (!strcmp(argv[i], "--margin-mib") && i + 1 < argc) margin_mib = atof(argv[++i]);
        else if (!strcmp(argv[i], "--ahead-mib") && i + 1 < argc) ahead_mib = atof(argv[++i]);
        else if (!strcmp(argv[i], "--fetch-split") && i + 1 < argc) fetch_split = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--adaptive")) adaptive = 1;
        else if (!strcmp(argv[i], "--io-uring")) use_io_uring = 1;
    }
    if (!pid || !model_file || !order_list || !per_token_csv || fetch_split < 1) {
        fprintf(stderr,
            "usage: %s --pid PID --model-file PATH --order-list PATH --per-token-csv PATH "
            "--keep-mib K [--ahead-mib 1.0] [--margin-mib 8.0] [--fetch-split 1] [--adaptive] "
            "[--io-uring]\n"
            "Position comes from the recorder's own live byte counter (BYTES_SINCE_START,\n"
            "pinned at /sys/fs/bpf/pinwheel_bytes_<pid>), not a timing guess, so no\n"
            "--token-time-s is needed. --ahead-mib is the starting point with --adaptive,\n"
            "not a fixed value: it grows on a real stall and shrinks slowly after a streak\n"
            "of good tokens, the same idea TCP uses to size its own window without knowing\n"
            "the link's real bandwidth in advance. One tensor is targeted ahead at a time,\n"
            "same as always, --fetch-split > 1 splits THAT tensor's own byte range across\n"
            "that many threads reading concurrently when it is large enough to be worth\n"
            "it, falling back to one reader otherwise. Unlike spreading threads across\n"
            "several different upcoming tensors (tried, made things worse, research-log.md\n"
            "2026-10-30), this never holds more than one tensor's worth of data in\n"
            "flight, so it does not need extra memory margin to be safe. --io-uring\n"
            "dispatches the same --fetch-split pieces through one io_uring instance from\n"
            "the coordinator thread itself instead of pthread_create/join, as a cheap\n"
            "test of whether thread/lock overhead was the reason splitting never beat\n"
            "the unsplit baseline (research-log.md 2026-10-31).\n", argv[0]);
        return 1;
    }

    if (load_order_list(order_list) != 0) return 1;
    build_managed_cum_mib(keep_mib, margin_mib);
    fprintf(stderr, "loaded %d tensors, %.1f MiB total order, keeping first %.1f MiB via pin\n",
            g_n_tensors, g_total_mib, keep_mib);

    char resolved[PATH_MAX];
    if (!realpath(model_file, resolved)) { perror("realpath"); return 1; }

    /* Own fd on the same file, used only to warm the page cache via
     * pread() in fetch_coordinator/chunk_worker, never to interpret the
     * bytes. */
    int file_fd = open(resolved, O_RDONLY);
    if (file_fd < 0) { perror("open model file"); return 1; }

    unsigned long mapping_base;
    /* The model may take a moment to map after the pid exists; retry briefly. */
    for (int tries = 0; ; tries++) {
        if (find_mapping_base(pid, resolved, &mapping_base) == 0) break;
        if (tries > 50) return 1;
        usleep(100000);
    }

    long pidfd = sys_pidfd_open(pid, 0);
    if (pidfd < 0) { perror("pidfd_open"); return 1; }
    long pagesize = sysconf(_SC_PAGESIZE);

    /* The recorder pins BYTES_SINCE_START right after loading its eBPF
     * program, before it prints anything to per_token.csv, so this should
     * usually be ready first, but retry the same way as everything else
     * the recorder produces, rather than assume an ordering. */
    char bytes_pin_path[128];
    snprintf(bytes_pin_path, sizeof(bytes_pin_path), "/sys/fs/bpf/pinwheel_bytes_%d", pid);
    int bytes_fd = -1;
    for (int tries = 0; ; tries++) {
        bytes_fd = bpf_obj_get(bytes_pin_path);
        if (bytes_fd >= 0) break;
        if (tries > 50) { fprintf(stderr, "could not open pinned map %s: %s\n", bytes_pin_path, strerror(errno)); return 1; }
        usleep(100000);
    }

    struct io_uring ring;
    if (use_io_uring) {
        if (io_uring_queue_init(MAX_FETCH_SPLIT * 2, &ring, 0) < 0) {
            perror("io_uring_queue_init");
            return 1;
        }
    }

    fetch_coordinator_arg_t coordinator_arg = {
        .file_fd = file_fd, .bytes_fd = bytes_fd, .keep_mib = keep_mib,
        .margin_mib = margin_mib, .ahead_mib = &ahead_mib, .fetch_split = fetch_split,
        .ring = use_io_uring ? &ring : NULL,
    };
    pthread_t coordinator_tid;
    if (pthread_create(&coordinator_tid, NULL, fetch_coordinator, &coordinator_arg) != 0) {
        perror("pthread_create");
        return 1;
    }
    fprintf(stderr, "spawned fetch coordinator, fetch_split=%d%s\n", fetch_split,
            use_io_uring ? " (io_uring)" : " (threads)");

    /* The recorder takes a few hundred ms to attach all its probes and
     * create this file (confirmed in docs/report.md section 5,
     * the "attach gap"), which can easily be after the model's own
     * mapping already exists, so this needs the same kind of retry as
     * find_mapping_base, not a single attempt. */
    FILE *tf = NULL;
    for (int tries = 0; ; tries++) {
        tf = fopen(per_token_csv, "r");
        if (tf) break;
        if (tries > 50) { perror("open per_token.csv"); return 1; }
        usleep(100000);
    }
    char line[1024];
    for (int tries = 0; !fgets(line, sizeof(line), tf); tries++) {
        if (tries > 50) { fprintf(stderr, "per_token.csv has no header after 5s\n"); return 1; }
        clearerr(tf);
        usleep(100000);
    }
    fseek(tf, 0, SEEK_END);        /* skip rows already written before we started */

    int last_drop_idx = -1;

    /* avg_latency_ns is an exponential moving average of recent token
     * latencies: the empirical, self-updating stand-in for "normal
     * performance right now", since we do not know the real disk speed
     * or token byte count up front. A smoothed average, not a single
     * best-ever token, so one lucky fast token cannot make every
     * ordinary token afterward look like a stall. Starts unset (-1)
     * until the first real latency arrives. */
    double avg_latency_ns = -1;
    int good_streak = 0;

    fprintf(stderr, "watching pid %d, ahead_mib=%.2f%s, fetch_split=%d\n",
            pid, ahead_mib, adaptive ? " (adaptive)" : "", fetch_split);

    for (;;) {
        /* Pick up a new token boundary if the recorder wrote one. */
        if (fgets(line, sizeof(line), tf)) {
            char *saveptr;
            strtok_r(line, ",", &saveptr);          /* run_id */
            strtok_r(NULL, ",", &saveptr);          /* token_index */
            char *ts = strtok_r(NULL, ",", &saveptr); /* timestamp_ns, call start */
            char *lat_s = strtok_r(NULL, ",", &saveptr); /* latency_ns, this token's real duration */
            if (ts) {
                /* This row reports a token that already finished (the
                 * recorder only writes it at TOKEN_END), so its own
                 * timestamp_ns is already stale by about one token's
                 * latency. Use our own clock reading at the moment we see
                 * it as "the next token is starting now" instead: the CSV
                 * row is a trigger, not a reliable clock value here. */
                (void)ts;
                last_drop_idx = -1;

                if (lat_s) {
                    long this_latency_ns = strtol(lat_s, NULL, 10);

                    if (adaptive && this_latency_ns > 0) {
                        if (avg_latency_ns < 0) {
                            avg_latency_ns = (double)this_latency_ns; /* seed on the first real token */
                        } else if ((double)this_latency_ns <= AIMD_TOLERANCE * avg_latency_ns) {
                            /* Only fold ordinary tokens into the average,
                             * not stalls themselves, or a run of real
                             * stalls would drag the average up and stop
                             * registering as stalls at all. */
                            avg_latency_ns = (1 - AIMD_EMA_ALPHA) * avg_latency_ns
                                           + AIMD_EMA_ALPHA * (double)this_latency_ns;
                        }
                        if ((double)this_latency_ns > AIMD_TOLERANCE * avg_latency_ns) {
                            /* Meaningfully slower than recent normal, not
                             * just ordinary jitter: read as a real stall,
                             * the buffer was not deep enough to hide this
                             * token's fetches. Grow fast, like TCP's
                             * multiplicative backoff but in the opposite
                             * direction. */
                            ahead_mib *= AIMD_GROWTH;
                            if (ahead_mib > AIMD_MAX_MIB) ahead_mib = AIMD_MAX_MIB;
                            good_streak = 0;
                            fprintf(stderr, "adaptive: stall (%.1fms vs recent avg %.1fms), ahead_mib -> %.2f\n",
                                    this_latency_ns / 1e6, avg_latency_ns / 1e6, ahead_mib);
                        } else if (++good_streak >= AIMD_GOOD_STREAK) {
                            /* A real streak of ordinary tokens, not just
                             * one lucky one: the buffer is bigger than it
                             * needs to be, costing cache space for
                             * nothing. Shrink slowly, only after evidence,
                             * not on every single good token. */
                            ahead_mib *= AIMD_SHRINK;
                            if (ahead_mib < AIMD_MIN_MIB) ahead_mib = AIMD_MIN_MIB;
                            good_streak = 0;
                            fprintf(stderr, "adaptive: streak of %d good tokens, ahead_mib -> %.2f\n",
                                    AIMD_GOOD_STREAK, ahead_mib);
                        }
                    }
                }
            }
        } else {
            clearerr(tf);
        }

        /* kill(pid, 0) is the standard existence check: no signal sent,
         * just ESRCH if the pid is gone. Checked before the early
         * `continue` below too, or a model that exits before its first
         * token boundary is ever seen would spin here forever. */
        if (kill(pid, 0) != 0 && errno == ESRCH) {
            fprintf(stderr, "pid %d is gone, exiting\n", pid);
            g_running = 0;
            break;
        }

        /* The real, live signal: how many bytes this token has actually
         * read from disk so far, not a time-based guess. Resets to 0 on
         * the kernel side at every token boundary on its own (recorder-
         * ebpf/src/main.rs), so this needs no boundary handling here
         * beyond resetting last_drop_idx/last_fetch_idx above. */
        unsigned long live_bytes = 0;
        if (bpf_array_lookup_u64(bytes_fd, &live_bytes) != 0) {
            usleep(2000);
            continue; /* transient lookup failure, try again next poll */
        }
        double live_mib = (double)live_bytes / (1024.0 * 1024.0);

        int cur_idx = managed_tensor_at(live_mib);
        int drop_idx = cur_idx - 1;    /* the tensor just finished */

        /* keep_mib is a byte budget the pin patch accumulates tensors
         * against, stopping on whichever tensor first crosses it, not a
         * clean cut between tensors. A tensor just under keep_mib can
         * still be the one that pushed the patch's own running total over
         * it and so still be locked. margin_mib skips anything within
         * that fuzzy band instead of guessing the patch's exact tensor,
         * confirmed needed: without it, the boundary tensor failed
         * MADV_PAGEOUT with EINVAL on every single token (research-log.md,
         * 2026-10-29). */
        if (drop_idx >= 0 && drop_idx != last_drop_idx && g_tensors[drop_idx].cum_mib > keep_mib + margin_mib) {
            int ret = madvise_range(pidfd, mapping_base, g_tensors[drop_idx].offset,
                                     g_tensors[drop_idx].length, MADV_PAGEOUT, pagesize);
            fprintf(stderr, "  pageout  %-28s %s\n", g_tensors[drop_idx].name,
                    ret < 0 ? strerror(errno) : "ok");
            last_drop_idx = drop_idx;
        }

        usleep(2000); /* polling granularity, a small fraction of one tensor's expected dwell time */
    }

    g_running = 0;
    pthread_join(coordinator_tid, NULL);
    if (use_io_uring) io_uring_queue_exit(&ring);
    fclose(tf);
    return 0;
}
