/* expert_cache_probe.c - unprivileged page-cache residency probe for the
 * security thread (experiments/hardware-evaluation groundwork).
 *
 * Threat model: a co-located, unprivileged process that can only read the
 * same model file (no special capability, no mlock, no ptrace), polling
 * which of OLMoE's 1024 experts (16 layers x 64 experts) currently have a
 * resident page, using preadv2(..., RWF_NOWAIT). This call returns the
 * data immediately if the page is cached, or EAGAIN if it would have to
 * block for a disk read, so it is a read of page-cache residency, not of
 * the model's weights themselves. Confirmed usable as an unprivileged
 * user, against a root-owned file, before this probe was written (see
 * docs/research-log.md, 2026-11-30: cachestat and mincore are both blocked
 * on this kernel, preadv2/RWF_NOWAIT is not).
 *
 * One page (the first 4 KiB of whichever tensor expert_map_olmoe.csv
 * lists first for that layer/expert pair, usually "down") stands in for
 * the whole expert. This is a coarse proxy, not a full-tensor check: a
 * real attack would likely sample more than one page per expert. Noted
 * as a limitation, not fixed here, since the point of this probe is to
 * find out whether even the cheapest version of this signal is usable
 * at all before building anything more elaborate.
 *
 * A plain "is it resident" poll does not work on its own: the successful
 * preadv2 read is itself a real access, which (confirmed empirically,
 * docs/research-log.md 2026-11-30) keeps every probed page permanently
 * "recently used" as far as the kernel's reclaim is concerned, so every
 * page looks resident forever regardless of what the model is actually
 * doing, purely because the prober itself keeps touching it. The same
 * problem Flush+Reload-style cache attacks solve by evicting the line
 * before each check: here, each round reads a page's current state
 * (does the MODEL still have it resident, i.e. did something refill it
 * since last round) and then evicts it with posix_fadvise(DONTNEED), so
 * the next round's residency reflects what happened since, not what the
 * prober itself just did. Evicting a clean, shared, file-backed page
 * from one fd evicts it from the whole page cache (same inode), so this
 * also means the probe disturbs the thing it measures, which is a real
 * limitation to report, not hidden.
 *
 * Output: one line per layer per round, "timestamp_ns,layer,mask_hex",
 * mask_hex is a 64-bit mask, bit k set means expert k's probe page was
 * found resident (before this round's own evict) at that round's
 * timestamp. Stops when the model process (--model-pid) exits, or after
 * --seconds if given instead.
 *
 * Usage:
 *   expert_cache_probe --map experiments/page-traces/results/maps/expert_map_olmoe.csv \
 *     --file ~/models/OLMoE-1B-7B-0125-Q4_K_M.gguf \
 *     --model-pid <pid> --out probe.csv [--interval-ms 5]
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <stdint.h>
#include <time.h>
#include <signal.h>
#include <sys/uio.h>
#include <fcntl.h> /* posix_fadvise */

#define N_LAYERS 16
#define N_EXPERTS 64

static long long offsets[N_LAYERS][N_EXPERTS];
static int seen[N_LAYERS][N_EXPERTS];

static long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long) ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

/* Minimal CSV field split, no quoting support needed for this file. */
static int split_csv(char *line, char **fields, int max_fields) {
    int n = 0;
    char *tok = strtok(line, ",\n");
    while (tok && n < max_fields) {
        fields[n++] = tok;
        tok = strtok(NULL, ",\n");
    }
    return n;
}

static int load_map(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) { perror("open map"); return -1; }
    char line[1024];
    if (!fgets(line, sizeof(line), f)) { fclose(f); return -1; }
    /* header: model,layer,expert_id,file_offset,length,tensor */
    int n_pairs = 0;
    while (fgets(line, sizeof(line), f)) {
        char *fields[8];
        int n = split_csv(line, fields, 8);
        if (n < 6) continue;
        int layer = atoi(fields[1]);
        int expert = atoi(fields[2]);
        long long off = atoll(fields[3]);
        if (layer < 0 || layer >= N_LAYERS || expert < 0 || expert >= N_EXPERTS) continue;
        if (seen[layer][expert]) continue; /* keep only the first tensor listed per expert */
        offsets[layer][expert] = off;
        seen[layer][expert] = 1;
        n_pairs++;
    }
    fclose(f);
    return n_pairs;
}

static int pid_alive(pid_t pid) {
    return kill(pid, 0) == 0 || errno != ESRCH;
}

int main(int argc, char **argv) {
    const char *map_path = NULL, *file_path = NULL, *out_path = NULL;
    pid_t model_pid = -1;
    double seconds = 0;
    int interval_ms = 5;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--map") && i + 1 < argc) map_path = argv[++i];
        else if (!strcmp(argv[i], "--file") && i + 1 < argc) file_path = argv[++i];
        else if (!strcmp(argv[i], "--out") && i + 1 < argc) out_path = argv[++i];
        else if (!strcmp(argv[i], "--model-pid") && i + 1 < argc) model_pid = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) seconds = atof(argv[++i]);
        else if (!strcmp(argv[i], "--interval-ms") && i + 1 < argc) interval_ms = atoi(argv[++i]);
    }
    if (!map_path || !file_path || !out_path || (model_pid < 0 && seconds <= 0)) {
        fprintf(stderr,
            "usage: %s --map <expert_map.csv> --file <model.gguf> --out <probe.csv> "
            "(--model-pid <pid> | --seconds <n>) [--interval-ms 5]\n", argv[0]);
        return 2;
    }

    memset(seen, 0, sizeof(seen));
    int n_pairs = load_map(map_path);
    if (n_pairs <= 0) { fprintf(stderr, "no (layer,expert) pairs loaded from %s\n", map_path); return 1; }
    fprintf(stderr, "expert_cache_probe: %d experts loaded, polling every %d ms\n", n_pairs, interval_ms);

    int fd = open(file_path, O_RDONLY);
    if (fd < 0) { perror("open model file"); return 1; }
    /* Without this, the probe's own fixed, ascending sweep through every
     * expert's offset, every round, looks exactly like a sequential scan to
     * the kernel's readahead heuristic, which then prefetches far ahead of
     * each page it sees, refilling pages we just evicted within the same
     * round regardless of what the model is doing (docs/research-log.md,
     * 2026-11-30). POSIX_FADV_RANDOM tells the kernel not to do that. */
    posix_fadvise(fd, 0, 0, POSIX_FADV_RANDOM);

    FILE *out = fopen(out_path, "w");
    if (!out) { perror("open out"); return 1; }
    setvbuf(out, NULL, _IOFBF, 1 << 20);
    fprintf(out, "timestamp_ns,layer,mask_hex\n");

    char buf[64];

    /* Start from a clean slate: evict every probed page before the first
     * round, so an initially-resident page (left over from before this
     * process even started) is not mistaken for something the model did. */
    for (int layer = 0; layer < N_LAYERS; layer++) {
        for (int expert = 0; expert < N_EXPERTS; expert++) {
            if (!seen[layer][expert]) continue;
            long long off = offsets[layer][expert];
            long long page_off = off - (off % 4096);
            posix_fadvise(fd, page_off, 4096, POSIX_FADV_DONTNEED);
        }
    }

    /* Flat (layer, expert) index list, shuffled fresh every round. On top of
     * POSIX_FADV_RANDOM above, this means the probe never visits offsets in
     * the same, file-order-correlated sequence twice in a row either, which
     * a readahead heuristic could otherwise still key off of. */
    int pair_layer[N_LAYERS * N_EXPERTS], pair_expert[N_LAYERS * N_EXPERTS];
    int n_flat = 0;
    for (int layer = 0; layer < N_LAYERS; layer++) {
        for (int expert = 0; expert < N_EXPERTS; expert++) {
            if (!seen[layer][expert]) continue;
            pair_layer[n_flat] = layer;
            pair_expert[n_flat] = expert;
            n_flat++;
        }
    }
    srand((unsigned) now_ns());

    long long start = now_ns();
    long long rounds = 0;
    uint64_t mask_by_layer[N_LAYERS];
    for (;;) {
        if (model_pid >= 0 && !pid_alive(model_pid)) break;
        if (seconds > 0 && (now_ns() - start) / 1e9 > seconds) break;

        for (int i = n_flat - 1; i > 0; i--) {
            int j = rand() % (i + 1);
            int tl = pair_layer[i]; pair_layer[i] = pair_layer[j]; pair_layer[j] = tl;
            int te = pair_expert[i]; pair_expert[i] = pair_expert[j]; pair_expert[j] = te;
        }

        long long ts = now_ns();
        memset(mask_by_layer, 0, sizeof(mask_by_layer));
        for (int i = 0; i < n_flat; i++) {
            int layer = pair_layer[i], expert = pair_expert[i];
            long long off = offsets[layer][expert];
            long long page_off = off - (off % 4096);
            struct iovec iov = { buf, sizeof(buf) };
            /* resident now (since we evicted it last round) means the
             * model refilled it in the meantime */
            ssize_t r = preadv2(fd, &iov, 1, page_off, RWF_NOWAIT);
            if (r >= 0) mask_by_layer[layer] |= (1ULL << expert);
            /* r < 0 with EAGAIN: page not resident. Any other errno: treated as absent too. */
            /* evict it again so the NEXT round's check reflects what
             * happens between now and then, not this round's own read */
            posix_fadvise(fd, page_off, 4096, POSIX_FADV_DONTNEED);
        }
        for (int layer = 0; layer < N_LAYERS; layer++) {
            fprintf(out, "%lld,%d,%016llx\n", ts, layer, (unsigned long long) mask_by_layer[layer]);
        }
        rounds++;

        long long elapsed_ms = (now_ns() - ts) / 1000000;
        long long sleep_ms = interval_ms - elapsed_ms;
        if (sleep_ms > 0) usleep(sleep_ms * 1000);
    }
    fclose(out);
    fprintf(stderr, "expert_cache_probe: %lld rounds written to %s\n", rounds, out_path);
    return 0;
}
