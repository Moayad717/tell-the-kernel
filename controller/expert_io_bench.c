#define _GNU_SOURCE
/* expert_io_bench: how fast can a decode step load the experts the router picked?
 *
 * Replays a random routing (K experts per layer, every layer, a few tokens) on the real model
 * file, through mmap, three ways, and prints MiB/s for each:
 *
 *   fault   T threads touch every page of each picked expert, split by rows the way llama.cpp's
 *           expert matmul splits work, and wait for each other after each layer. This is what
 *           stock mmap does: the reads happen one page fault (plus 128 KiB read-around) at a time.
 *   hint    the same, but first ask the kernel for all K experts of the layer at once with
 *           madvise(MADV_WILLNEED), in pieces of CHUNK KiB. A single WILLNEED is capped at the
 *           device's readahead size (128 KiB here), so one call per expert would read only its
 *           first 128 KiB. This is what the --moe-hint engine change does.
 *   pread   P threads pread() the picked experts into a scratch buffer, the best this drive can
 *           do with that many requests in flight (reference, not usable by the engine as is).
 *
 * Before each method the file's cached pages are dropped with posix_fadvise(DONTNEED), which
 * needs no root but only works for pages no process has mapped: the bench unmaps between methods.
 * Do not run while llama.cpp has the same model file open.
 *
 * usage: expert_io_bench MODEL.gguf expert_map.csv [tokens=3] [threads=6] [chunk_kib=128] [seed=1]
 * expert_map.csv is analysis/gguf_map.py's expert_map_<model>.csv (layer, expert_id, offset, length).
 */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

typedef struct { long long off, len; } range_t;

static int n_layer = 0, n_expert = 0, k_used = 8;
static range_t *parts = NULL; /* [layer][expert][part] */
static int n_part = 0;
static unsigned char *map = NULL;
static long page;

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

static range_t *part(int l, int e, int p) { return &parts[((size_t) l * n_expert + e) * n_part + p]; }

/* one routed step: picks[l][k] */
static int *picks;
static int n_tok, n_thr;
static long long chunk;
static pthread_barrier_t bar;
static volatile unsigned long sink;

typedef struct { int id; } targ_t;

static void touch_share(int id, int l) {
    for (int k = 0; k < k_used; k++) {
        int e = picks[(size_t) l * k_used + k];
        for (int p = 0; p < n_part; p++) {
            range_t *r = part(l, e, p);
            long long a = r->off + r->len * id / n_thr, b = r->off + r->len * (id + 1) / n_thr;
            unsigned long s = 0;
            for (long long x = a; x < b; x += page) s += map[x];
            sink += s;
        }
    }
}

static void hint_layer(int l) {
    for (int k = 0; k < k_used; k++) {
        int e = picks[(size_t) l * k_used + k];
        for (int p = 0; p < n_part; p++) {
            range_t *r = part(l, e, p);
            long long a = r->off & ~(page - 1), end = r->off + r->len;
            for (long long x = a; x < end; x += chunk) {
                long long n = end - x < chunk ? end - x : chunk;
                madvise(map + x, (size_t) n, MADV_WILLNEED);
            }
        }
    }
}

static int use_hint = 0;
static int cur_tok = 0;

static void *fault_worker(void *v) {
    int id = ((targ_t *) v)->id;
    for (int l = 0; l < n_layer; l++) {
        if (id == 0 && use_hint) hint_layer(l);
        pthread_barrier_wait(&bar);
        touch_share(id, l);
        pthread_barrier_wait(&bar);
    }
    return NULL;
}

static double run_mmap(int fd, long long fsize, int hint) {
    map = mmap(NULL, (size_t) fsize, PROT_READ, MAP_SHARED, fd, 0);
    if (map == MAP_FAILED) { perror("mmap"); exit(1); }
    use_hint = hint;
    double t0 = now();
    pthread_t th[64];
    targ_t ta[64];
    pthread_barrier_init(&bar, NULL, (unsigned) n_thr);
    for (int i = 0; i < n_thr; i++) { ta[i].id = i; pthread_create(&th[i], NULL, fault_worker, &ta[i]); }
    for (int i = 0; i < n_thr; i++) pthread_join(th[i], NULL);
    pthread_barrier_destroy(&bar);
    double dt = now() - t0;
    munmap(map, (size_t) fsize);
    return dt;
}

/* pread reference: a shared queue of (range) jobs per layer, P threads */
static int pfd;
static range_t *jobs;
static int n_jobs;
static int next_job;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static void *pread_worker(void *v) {
    (void) v;
    char *buf = aligned_alloc(4096, 1 << 20);
    for (;;) {
        pthread_mutex_lock(&mu);
        int j = next_job++;
        pthread_mutex_unlock(&mu);
        if (j >= n_jobs) break;
        long long off = jobs[j].off, left = jobs[j].len;
        while (left > 0) {
            ssize_t got = pread(pfd, buf, left < (1 << 20) ? (size_t) left : (1 << 20), off);
            if (got <= 0) break;
            off += got; left -= got;
        }
    }
    free(buf);
    return NULL;
}
static double run_pread(int fd) {
    pfd = fd;
    jobs = malloc(sizeof(range_t) * (size_t) k_used * n_part);
    double t0 = now();
    for (int l = 0; l < n_layer; l++) {
        n_jobs = 0;
        for (int k = 0; k < k_used; k++)
            for (int p = 0; p < n_part; p++) jobs[n_jobs++] = *part(l, picks[(size_t) l * k_used + k], p);
        next_job = 0;
        pthread_t th[64];
        for (int i = 0; i < n_thr; i++) pthread_create(&th[i], NULL, pread_worker, NULL);
        for (int i = 0; i < n_thr; i++) pthread_join(th[i], NULL);
    }
    double dt = now() - t0;
    free(jobs);
    return dt;
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: %s MODEL.gguf expert_map.csv [tokens=3] [threads=6] [chunk_kib=128] [seed=1]\n", argv[0]);
        return 2;
    }
    n_tok = argc > 3 ? atoi(argv[3]) : 3;
    n_thr = argc > 4 ? atoi(argv[4]) : 6;
    chunk = (argc > 5 ? atoll(argv[5]) : 128) * 1024;
    unsigned seed = argc > 6 ? (unsigned) atoi(argv[6]) : 1;
    page = sysconf(_SC_PAGESIZE);
    if (n_thr < 1 || n_thr > 64) { fprintf(stderr, "threads must be 1..64\n"); return 2; }

    FILE *f = fopen(argv[2], "r");
    if (!f) { perror(argv[2]); return 1; }
    char line[1024];
    /* first pass: sizes */
    int max_l = -1, max_e = -1, np = 0, first_l = -1, first_e = -1;
    if (!fgets(line, sizeof line, f)) return 1;
    while (fgets(line, sizeof line, f)) {
        int l, e;
        long long off, len;
        char *c = strchr(line, ',');
        if (!c || sscanf(c + 1, "%d,%d,%lld,%lld", &l, &e, &off, &len) != 4) continue;
        if (l > max_l) max_l = l;
        if (e > max_e) max_e = e;
        if (first_l < 0) { first_l = l; first_e = e; }
        if (l == first_l && e == first_e) np++;
    }
    n_layer = max_l + 1; n_expert = max_e + 1; n_part = np;
    parts = calloc((size_t) n_layer * n_expert * n_part, sizeof(range_t));
    int *fill = calloc((size_t) n_layer * n_expert, sizeof(int));
    rewind(f);
    if (!fgets(line, sizeof line, f)) return 1;
    while (fgets(line, sizeof line, f)) {
        int l, e;
        long long off, len;
        char *c = strchr(line, ',');
        if (!c || sscanf(c + 1, "%d,%d,%lld,%lld", &l, &e, &off, &len) != 4) continue;
        int i = fill[(size_t) l * n_expert + e]++;
        if (i < n_part) { part(l, e, i)->off = off; part(l, e, i)->len = len; }
    }
    fclose(f);
    double mib_tok = 0;
    for (int p = 0; p < n_part; p++) mib_tok += part(0, 0, p)->len;
    mib_tok = mib_tok * k_used * n_layer / 1048576.0;

    int fd = open(argv[1], O_RDONLY);
    if (fd < 0) { perror(argv[1]); return 1; }
    struct stat st;
    fstat(fd, &st);

    printf("layers %d, experts %d, parts per expert %d, %d picked per layer, %.0f MiB per token\n",
           n_layer, n_expert, n_part, k_used, mib_tok);
    printf("tokens %d, threads %d, hint chunk %lld KiB\n", n_tok, n_thr, chunk / 1024);

    srand(seed);
    picks = malloc(sizeof(int) * (size_t) n_layer * k_used);
    const char *names[3] = {"fault", "hint", "pread"};
    double tot[3] = {0, 0, 0};
    for (int t = 0; t < n_tok; t++) {
        for (int l = 0; l < n_layer; l++)
            for (int k = 0; k < k_used; k++) {
                int e, dup;
                do {
                    e = rand() % n_expert;
                    dup = 0;
                    for (int j = 0; j < k; j++) dup |= picks[(size_t) l * k_used + j] == e;
                } while (dup);
                picks[(size_t) l * k_used + k] = e;
            }
        for (int m = 0; m < 3; m++) {
            posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
            double dt = m == 2 ? run_pread(fd) : run_mmap(fd, st.st_size, m == 1);
            tot[m] += dt;
            printf("token %d %-5s %7.3f s  %7.0f MiB/s\n", t, names[m], dt, mib_tok / dt);
            fflush(stdout);
        }
    }
    posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
    for (int m = 0; m < 3; m++)
        printf("mean %-5s %7.0f MiB/s  (%.2f s per token if every expert is missing)\n", names[m],
               mib_tok * n_tok / tot[m], tot[m] / n_tok);
    printf("hint against fault: %.2fx\n", tot[0] / tot[1]);
    close(fd);
    return 0;
}
