/* valve_pressure_test.c - when does the valve actually fire?
 *
 * The other shrinker tests make pressure with bursts of anonymous memory,
 * which drives reclaim into its hardest mode. An LLM under a cap does
 * something much gentler: it streams a file larger than the cap through the
 * page cache, over and over. This test does exactly that while holding
 * group-bound pins, and counts how many groups the kernel takes back.
 *
 * The kernel asks a shrinker for about (count_objects >> priority) * 2
 * objects per reclaim pass, and ordinary cgroup reclaim runs at priority 12,
 * so how the module COUNTS its objects decides whether it is ever asked.
 *
 * Setup (QEMU): a disk image holding one file larger than the cap, mounted
 * read-only, and a cgroup pw with memory.max (the init script sets it, runs
 * this inside it, and drops caches first so the pages are charged to pw).
 *
 * The file is streamed once before anything is pinned (see main).
 *
 * usage: valve_pressure_test FILE PIN_MIB PASSES [groups|pages]
 * Prints one line: pinned and released groups, time, major faults.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

struct pin_range { uint64_t uaddr; uint64_t len; };
struct group_range { uint64_t group_id; uint64_t uaddr; uint64_t len; };
#define PIN _IOW('P', 1, struct pin_range)
#define UNPIN _IOW('P', 2, struct pin_range)
#define REG _IOW('P', 3, struct group_range)
struct released_map { uint64_t bits[64]; };
#define RELEASED _IOR('P', 5, struct released_map)
#define VALVE _IOW('P', 6, uint64_t)

#define PAGE 4096UL
/* one OLMoE expert slice is about 1.2 MiB */
#define GROUP_BYTES (310 * PAGE)
#define CHANNEL_BYTES (8 * PAGE)
#define MAX_GROUPS 800

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    if (argc != 4 && argc != 5) { fprintf(stderr, "usage: %s FILE PIN_MIB PASSES [groups|pages]\n", argv[0]); return 2; }
    size_t pin_bytes = (size_t) atol(argv[2]) << 20;
    int passes = atoi(argv[3]);
    int ffd = open(argv[1], O_RDONLY);
    struct stat st;
    if (ffd < 0 || fstat(ffd, &st)) { perror("file"); return 1; }
    uint8_t *map = mmap(NULL, st.st_size, PROT_READ, MAP_SHARED, ffd, 0);
    if (map == MAP_FAILED) { perror("mmap"); return 1; }

    int ng = pin_bytes / GROUP_BYTES;
    if (ng > MAX_GROUPS || ng * GROUP_BYTES >= (size_t) st.st_size) { fprintf(stderr, "too many groups\n"); return 2; }

    /* spread over several files: one file is capped at 256 MiB */
    int fds[4], nfd = 4;
    for (int i = 0; i < nfd; i++) {
        fds[i] = open("/dev/pinwheel-pin", O_RDWR);
        if (fds[i] < 0) { perror("device"); return 1; }
    }
    uint64_t *slots = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fds[0], 0);
    if (slots == MAP_FAILED) { perror("channel"); return 1; }

    uint64_t unit = argc == 5 && !strcmp(argv[4], "pages");
    if (ioctl(fds[0], VALVE, &unit)) { perror("valve unit"); return 1; }

    /* Fill the cache to the cap BEFORE pinning. The first time a cgroup hits its
     * limit, reclaim stalls and drops to its lowest priority, and everything is
     * released in either unit. What matters is the steady state afterwards. */
    {
        volatile uint8_t warm = 0;
        for (size_t off = (size_t) (atol(argv[2]) << 20) + (16UL << 20); off < (size_t) st.st_size; off += PAGE)
            warm += map[off];
    }

    int pinned = 0;
    for (int g = 0; g < ng; g++) {
        struct group_range r = { 1000 + g, (uint64_t) (map + g * GROUP_BYTES), GROUP_BYTES };
        long slot = ioctl(fds[0], REG, &r);
        if (slot < 0) { perror("register"); return 1; }
        slots[slot] = (uint64_t) (1 + g % 60000) << 48;
        struct pin_range p = { r.uaddr, r.len };
        if (ioctl(fds[g % nfd], PIN, &p) == 0) pinned++;
    }

    struct rusage a, b;
    getrusage(RUSAGE_SELF, &a);
    double t0 = now();
    volatile uint8_t sink = 0;
    /* releases are polled every 16 MiB, to see WHEN they happen */
    long first_mib = -1, per_pass[16] = {0}, streamed = 0;
    for (int pass = 0; pass < passes; pass++)
        for (size_t off = ng * GROUP_BYTES; off < (size_t) st.st_size; off += PAGE) {
            sink += map[off];
            streamed += PAGE;
            if (streamed % (16L << 20) == 0)
                for (int i = 0; i < nfd; i++) {
                    struct released_map m;
                    long n = ioctl(fds[i], RELEASED, &m);
                    if (n > 0) { per_pass[pass < 16 ? pass : 15] += n; if (first_mib < 0) first_mib = streamed >> 20; }
                }
        }
    printf("WHEN first release after %ld MiB streamed; by pass:", first_mib);
    for (int pass = 0; pass < passes && pass < 16; pass++) printf(" %ld", per_pass[pass]);
    printf("\n");
    double secs = now() - t0;
    getrusage(RUSAGE_SELF, &b);

    /* a group the kernel took back is no longer pinned: UNPIN says ENOENT */
    int released = 0;
    for (int g = 0; g < ng; g++) {
        struct pin_range p = { (uint64_t) (map + g * GROUP_BYTES), GROUP_BYTES };
        if (ioctl(fds[g % nfd], UNPIN, &p) != 0 && errno == ENOENT) released++;
    }
    printf("RESULT unit=%s ", unit ? "pages" : "groups");
    printf("pin_mib=%ld groups_pinned=%d released=%d seconds=%.2f major_faults=%ld\n",
           atol(argv[2]), pinned, released - (ng - pinned), secs, b.ru_majflt - a.ru_majflt);
    return 0;
}
