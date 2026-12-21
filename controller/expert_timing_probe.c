/* expert_timing_probe.c - passive page-cache TIMING probe, the second
 * feasibility test for the security thread (see docs/research-log.md,
 * 2026-11-30, for the first test and why it failed).
 *
 * The first probe (expert_cache_probe.c) tried to actively evict each
 * expert's page then check whether it came back, and failed for two
 * confirmed reasons: a plain preadv2(RWF_NOWAIT) read is itself a real
 * access that keeps a page "recently used" regardless of what the model
 * does, and the only unprivileged active-eviction primitive this
 * machine allows, self-mmap + MADV_PAGEOUT, only succeeds on a page
 * nobody else has touched recently, which is exactly when it carries no
 * signal anyway.
 *
 * This probe forces nothing. It periodically issues an ordinary,
 * BLOCKING pread() on one page per expert and times it. A fast read
 * (page cache hit, no disk access) means that page is currently
 * resident; a slow one (real disk latency) means it was not, and just
 * got read in. Under a tight memory cap the model is already causing
 * heavy real eviction on its own (confirmed: ~400 MiB/token of reads at
 * the 1254 MiB OLMoE cap), so this measures the victim's own natural
 * churn, not anything the probe forces, and never touches a page the
 * probe does not also faithfully report as touched (no eviction, so no
 * false protection effect either).
 *
 * Real limitation, stated plainly, not hidden: this probe's OWN reads
 * add to disk contention under a cap that is already thrashing, so it
 * still disturbs the victim's timing to some degree, just not by
 * forcing eviction directly.
 *
 * Output: one line per expert checked, "timestamp_ns,layer,expert,latency_ns".
 * Checks experts round-robin, in a shuffled order each pass (same reason
 * as expert_cache_probe.c: do not look like a sequential scan to the
 * kernel's readahead heuristic).
 *
 * Usage:
 *   expert_timing_probe --map expert_map_olmoe.csv --file model.gguf \
 *     --model-pid <pid> --out timing.csv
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

#define N_LAYERS 16
#define N_EXPERTS 64

static long long offsets[N_LAYERS][N_EXPERTS];
static int seen[N_LAYERS][N_EXPERTS];

static long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long) ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static int split_csv(char *line, char **fields, int max_fields) {
    int n = 0;
    char *tok = strtok(line, ",\n");
    while (tok && n < max_fields) { fields[n++] = tok; tok = strtok(NULL, ",\n"); }
    return n;
}

static int load_map(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) { perror("open map"); return -1; }
    char line[1024];
    if (!fgets(line, sizeof(line), f)) { fclose(f); return -1; }
    int n_pairs = 0;
    while (fgets(line, sizeof(line), f)) {
        char *fields[8];
        int n = split_csv(line, fields, 8);
        if (n < 6) continue;
        int layer = atoi(fields[1]);
        int expert = atoi(fields[2]);
        long long off = atoll(fields[3]);
        if (layer < 0 || layer >= N_LAYERS || expert < 0 || expert >= N_EXPERTS) continue;
        if (seen[layer][expert]) continue;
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
    int pause_us_between_rounds = 0; /* 0: go flat out, round-robin as fast as reads allow */

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--map") && i + 1 < argc) map_path = argv[++i];
        else if (!strcmp(argv[i], "--file") && i + 1 < argc) file_path = argv[++i];
        else if (!strcmp(argv[i], "--out") && i + 1 < argc) out_path = argv[++i];
        else if (!strcmp(argv[i], "--model-pid") && i + 1 < argc) model_pid = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) seconds = atof(argv[++i]);
        else if (!strcmp(argv[i], "--round-pause-us") && i + 1 < argc) pause_us_between_rounds = atoi(argv[++i]);
    }
    if (!map_path || !file_path || !out_path || (model_pid < 0 && seconds <= 0)) {
        fprintf(stderr,
            "usage: %s --map <expert_map.csv> --file <model.gguf> --out <timing.csv> "
            "(--model-pid <pid> | --seconds <n>) [--round-pause-us 0]\n", argv[0]);
        return 2;
    }

    memset(seen, 0, sizeof(seen));
    int n_pairs = load_map(map_path);
    if (n_pairs <= 0) { fprintf(stderr, "no (layer,expert) pairs loaded\n"); return 1; }

    int fd = open(file_path, O_RDONLY);
    if (fd < 0) { perror("open model file"); return 1; }
    posix_fadvise(fd, 0, 0, POSIX_FADV_RANDOM);

    FILE *out = fopen(out_path, "w");
    if (!out) { perror("open out"); return 1; }
    setvbuf(out, NULL, _IOFBF, 1 << 20);
    fprintf(out, "timestamp_ns,layer,expert,latency_ns\n");

    int pair_layer[N_LAYERS * N_EXPERTS], pair_expert[N_LAYERS * N_EXPERTS];
    int n_flat = 0;
    for (int layer = 0; layer < N_LAYERS; layer++)
        for (int expert = 0; expert < N_EXPERTS; expert++)
            if (seen[layer][expert]) { pair_layer[n_flat] = layer; pair_expert[n_flat] = expert; n_flat++; }
    srand((unsigned) now_ns());

    fprintf(stderr, "expert_timing_probe: %d experts, timing blocking reads, no eviction\n", n_flat);

    char buf[4096];
    long long start = now_ns();
    long long n_reads = 0;
    while (1) {
        if (model_pid >= 0 && !pid_alive(model_pid)) break;
        if (seconds > 0 && (now_ns() - start) / 1e9 > seconds) break;

        for (int i = n_flat - 1; i > 0; i--) {
            int j = rand() % (i + 1);
            int tl = pair_layer[i]; pair_layer[i] = pair_layer[j]; pair_layer[j] = tl;
            int te = pair_expert[i]; pair_expert[i] = pair_expert[j]; pair_expert[j] = te;
        }
        for (int i = 0; i < n_flat; i++) {
            if (model_pid >= 0 && (i % 64 == 0) && !pid_alive(model_pid)) break;
            int layer = pair_layer[i], expert = pair_expert[i];
            long long off = offsets[layer][expert];
            long long page_off = off - (off % 4096);

            long long t0 = now_ns();
            ssize_t r = pread(fd, buf, sizeof(buf), page_off); /* ordinary BLOCKING read, times out to real disk latency if not cached */
            long long t1 = now_ns();
            if (r < 0) continue;
            fprintf(out, "%lld,%d,%d,%lld\n", t0, layer, expert, t1 - t0);
            n_reads++;
        }
        if (pause_us_between_rounds > 0) usleep(pause_us_between_rounds);
    }
    fclose(out);
    fprintf(stderr, "expert_timing_probe: %lld timed reads written to %s\n", n_reads, out_path);
    return 0;
}
