#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <sys/stat.h>

/* Tests whether this disk's real throughput depends on how many reads
 * are in flight at once. Our whole "speed limit" math (thesis-master-
 * plan.md section 6) assumed disk speed is one fixed number, measured
 * under ordinary single-stream mmap readahead. NVMe drives are built
 * around parallelism and are commonly rated well above what a single
 * request stream can pull from them, so that assumption is worth
 * checking directly, not trusting. --threads 1 reproduces the
 * single-stream case; --threads N splits the file into N contiguous
 * regions and reads them all at once, each from its own thread, same
 * total bytes read either way, only the concurrency changes. */

typedef struct {
    int fd;
    off_t start;
    off_t len;
    size_t chunk;
} worker_arg_t;

static void *worker(void *arg_v) {
    worker_arg_t *a = (worker_arg_t *)arg_v;
    char *buf = malloc(a->chunk);
    off_t pos = a->start;
    off_t end = a->start + a->len;
    while (pos < end) {
        size_t want = a->chunk;
        if ((off_t)want > end - pos) want = (size_t)(end - pos);
        ssize_t got = pread(a->fd, buf, want, pos);
        if (got <= 0) break;
        pos += got;
    }
    free(buf);
    return NULL;
}

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

int main(int argc, char **argv) {
    const char *path = NULL;
    int threads = 1;
    size_t chunk_kib = 128;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--file") && i + 1 < argc) path = argv[++i];
        else if (!strcmp(argv[i], "--threads") && i + 1 < argc) threads = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--chunk-kib") && i + 1 < argc) chunk_kib = (size_t)atoi(argv[++i]);
    }
    if (!path || threads < 1) {
        fprintf(stderr, "usage: %s --file PATH [--threads N] [--chunk-kib 128]\n"
                        "Drop caches first (sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches')\n"
                        "or this measures RAM, not disk.\n", argv[0]);
        return 1;
    }

    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror("open"); return 1; }
    struct stat st;
    if (fstat(fd, &st) != 0) { perror("fstat"); return 1; }
    off_t filesize = st.st_size;

    pthread_t *tids = malloc(threads * sizeof(pthread_t));
    worker_arg_t *args = malloc(threads * sizeof(worker_arg_t));
    off_t region = filesize / threads;

    double t0 = now_s();
    for (int i = 0; i < threads; i++) {
        args[i].fd = fd;
        args[i].start = (off_t)i * region;
        args[i].len = (i == threads - 1) ? (filesize - args[i].start) : region;
        args[i].chunk = chunk_kib * 1024;
        pthread_create(&tids[i], NULL, worker, &args[i]);
    }
    for (int i = 0; i < threads; i++) pthread_join(tids[i], NULL);
    double elapsed = now_s() - t0;

    double mib = (double)filesize / (1024.0 * 1024.0);
    printf("threads=%d  file=%.1f MiB  time=%.3fs  throughput=%.1f MiB/s\n",
           threads, mib, elapsed, mib / elapsed);

    close(fd);
    return 0;
}
