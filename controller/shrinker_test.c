/* shrinker_test.c - tests the memory-pressure shrinker in
 * controller/rust_pinwheel_pin.rs, plus the ungrouped-pin safety property
 *: group-bound pins are handed back lowest probability first when the
 * kernel is short on memory, and a plain pin is never touched.
 *
 * Two real pressure sources, both used:
 *   A. drop_caches=2, the kernel's own "run every shrinker now" button.
 *   B. A memory hog that eats the guest's RAM until reclaim actually runs.
 *
 * The release order is read back from the kernel log, not assumed: each
 * release prints "released group N", and this test parses /dev/kmsg.
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdatomic.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
#include <sys/wait.h>

struct pin_range { uint64_t uaddr; uint64_t len; };
struct group_range { uint64_t group_id; uint64_t uaddr; uint64_t len; };
#define PIN _IOW('P', 1, struct pin_range)
#define UNPIN _IOW('P', 2, struct pin_range)
#define REG _IOW('P', 3, struct group_range)
#define UNREG _IOW('P', 4, struct group_range)

#define PAGE 4096UL
#define GROUP_PAGES 1024UL
#define GROUP_BYTES (GROUP_PAGES * PAGE)
#define CHANNEL_BYTES (8 * PAGE)

static int failures;
#define CHECK(cond, ...) do { if (cond) { printf("  ok:   "); } else { printf("  FAIL: "); failures++; } printf(__VA_ARGS__); printf("\n"); } while (0)

static void *region(size_t pages) {
    void *p = mmap(NULL, pages * PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) { perror("mmap region"); exit(1); }
    memset(p, 0xAB, pages * PAGE); /* real, resident pages, not the shared zero page */
    return p;
}

static int do_pin(int fd, void *p, size_t bytes) {
    struct pin_range r = { (uint64_t) p, bytes };
    return ioctl(fd, PIN, &r) < 0 ? -errno : 0;
}
static int do_unpin(int fd, void *p, size_t bytes) {
    struct pin_range r = { (uint64_t) p, bytes };
    return ioctl(fd, UNPIN, &r) < 0 ? -errno : 0;
}
static long do_reg(int fd, uint64_t id, void *p, size_t bytes) {
    struct group_range g = { id, (uint64_t) p, bytes };
    long r = ioctl(fd, REG, &g);
    return r < 0 ? -errno : r;
}

#define PROB_SHIFT 48
static _Atomic uint64_t *slots;
static void set_prob(long slot, uint16_t prob) {
    atomic_store(&slots[slot], (uint64_t) prob << PROB_SHIFT);
}

/* ---- kernel log reader: which groups did the shrinker release, in order ---- */
static int kfd;
static void kmsg_mark(void) { lseek(kfd, 0, SEEK_END); }
static int kmsg_released(int *order, int max) {
    int n = 0;
    char rec[2048];
    for (;;) {
        ssize_t r = read(kfd, rec, sizeof(rec) - 1);
        if (r < 0) { if (errno == EPIPE) continue; break; } /* EAGAIN: caught up */
        rec[r] = 0;
        char *m = strstr(rec, "released group ");
        if (m && n < max) order[n++] = atoi(m + strlen("released group "));
    }
    return n;
}

static void show(const char *label, int *o, int n) {
    printf("  %s:", label);
    for (int i = 0; i < n; i++) printf(" %d", o[i]);
    printf("\n");
}

static void drop_caches(void) {
    int f = open("/proc/sys/vm/drop_caches", O_WRONLY);
    if (f < 0) { perror("drop_caches"); exit(1); }
    if (write(f, "2", 1) != 1) perror("write drop_caches");
    close(f);
}

static long mem_available_kb(void) {
    FILE *f = fopen("/proc/meminfo", "r");
    char line[256]; long v = -1;
    while (f && fgets(line, sizeof line, f)) if (sscanf(line, "MemAvailable: %ld kB", &v) == 1) break;
    if (f) fclose(f);
    return v;
}

/* Eat RAM until the kernel really has to reclaim. A forked child does the
 * eating and may well be OOM-killed at the end, that is expected and fine:
 * the parent (this test, with its pins) is shielded from the OOM killer, and
 * all that matters is that real reclaim ran while the pins were held. */
static void hog(void) {
    long start = mem_available_kb();
    pid_t pid = fork();
    if (pid == 0) {
        const size_t step = 1UL << 20;
        for (;;) {
            char *p = mmap(NULL, step, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
            if (p == MAP_FAILED) _exit(0);
            memset(p, 1, step);
        }
    }
    /* Parent only, AFTER the fork: a child that inherited -1000 would be
     * unkillable and the OOM killer would panic the guest instead. */
    int adj = open("/proc/self/oom_score_adj", O_WRONLY);
    if (adj >= 0) { if (write(adj, "-1000", 5) < 0) perror("oom_score_adj"); close(adj); }
    int st = 0;
    waitpid(pid, &st, 0);
    printf("  hog child %s (MemAvailable %ld -> %ld MiB)\n",
           WIFSIGNALED(st) ? "was OOM-killed, as expected" : "ran out of address space",
           start >> 10, mem_available_kb() >> 10);
    usleep(300000);
}

int main(void) {
    kfd = open("/dev/kmsg", O_RDONLY | O_NONBLOCK);
    if (kfd < 0) { perror("/dev/kmsg"); return 1; }
    int fd = open("/dev/pinwheel-pin", O_RDWR);
    if (fd < 0) { perror("open device"); return 1; }
    slots = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (slots == MAP_FAILED) { perror("mmap channel"); return 1; }

    void *g[4]; long slot[4]; void *u;
    for (int i = 1; i <= 3; i++) {
        g[i] = region(GROUP_PAGES);
        slot[i] = do_reg(fd, i, g[i], GROUP_BYTES);
    }
    u = region(256); /* ungrouped: its address matches no registered group */

    printf("\n== 1. group-bound pin and plain pin both work ==\n");
    for (int i = 1; i <= 3; i++) CHECK(do_pin(fd, g[i], GROUP_BYTES) == 0, "pin group %d", i);
    CHECK(do_pin(fd, u, 256 * PAGE) == 0, "pin the ungrouped range");
    CHECK(do_pin(fd, g[1], GROUP_BYTES) == -EBUSY, "pinning an already-pinned group is refused (EBUSY)");

    printf("\n== 2. pressure A (drop_caches): lowest probability released first ==\n");
    set_prob(slot[1], 500); set_prob(slot[2], 100); set_prob(slot[3], 900);
    printf("  probabilities: group 1 = 500, group 2 = 100, group 3 = 900\n");
    kmsg_mark();
    drop_caches();
    int order[16]; int n = kmsg_released(order, 16);
    show("released order", order, n);
    CHECK(n == 3 && order[0] == 2 && order[1] == 1 && order[2] == 3, "order is 2, 1, 3 (ascending probability)");
    for (int i = 1; i <= 3; i++) CHECK(do_unpin(fd, g[i], GROUP_BYTES) == -ENOENT, "group %d already released (UNPIN says ENOENT)", i);
    CHECK(do_unpin(fd, u, 256 * PAGE) == 0, "ungrouped pin untouched by the shrinker (UNPIN still succeeds)");
    CHECK(do_pin(fd, u, 256 * PAGE) == 0, "ungrouped range re-pinned for the next round");

    printf("\n== 3. pressure B (real memory exhaustion), different probabilities ==\n");
    for (int i = 1; i <= 3; i++) CHECK(do_pin(fd, g[i], GROUP_BYTES) == 0, "re-pin group %d after release", i);
    set_prob(slot[1], 300); set_prob(slot[2], 900); set_prob(slot[3], 100);
    printf("  probabilities: group 1 = 300, group 2 = 900, group 3 = 100\n");
    kmsg_mark();
    hog();
    n = kmsg_released(order, 16);
    show("released order", order, n);
    CHECK(n >= 1, "real memory pressure made the shrinker run (%d group(s) released)", n);
    int want[3] = { 3, 1, 2 }; int prefix_ok = 1;
    for (int i = 0; i < n && i < 3; i++) if (order[i] != want[i]) prefix_ok = 0;
    CHECK(prefix_ok, "whatever was released followed ascending probability (3, then 1, then 2)");
    CHECK(do_unpin(fd, u, 256 * PAGE) == 0, "ungrouped pin still intact after real pressure");

    printf("\n== 4. ownership, close cleanup, unregister ==\n");
    int fd2 = open("/dev/pinwheel-pin", O_RDWR);
    /* make sure group 1 is unpinned and registered, then fd2 takes it */
    do_unpin(fd, g[1], GROUP_BYTES);
    CHECK(do_pin(fd2, g[1], GROUP_BYTES) == 0, "second file pins group 1");
    CHECK(do_unpin(fd, g[1], GROUP_BYTES) == -ENOENT, "first file cannot unpin the second file's pin");
    close(fd2);
    CHECK(do_pin(fd, g[1], GROUP_BYTES) == 0, "closing the second file released its pin (first file can pin again)");

    set_prob(slot[1], 777);
    struct group_range gr = { 1, 0, 0 };
    CHECK(ioctl(fd, UNREG, &gr) == 0, "unregister group 1 (it was pinned)");
    long again = do_reg(fd, 9, g[1], GROUP_BYTES);
    CHECK(again == slot[1], "new group reuses the freed slot (%ld)", again);
    CHECK(atomic_load(&slots[again]) == 0, "reused slot starts at zero, not the old 777 claim");
    CHECK(do_pin(fd, g[1], GROUP_BYTES) == 0, "unregister released the old pin (new group pins the same range)");


    printf("\n== 5. the same caps hold on the group-bound path (needs a 2 GiB guest) ==\n");
    {
        const size_t MiB = 1UL << 20;
        void *big = region(257 * MiB / PAGE);
        do_reg(fd, 100, big, 257 * MiB);
        CHECK(do_pin(fd, big, 257 * MiB) == -EDQUOT, "one file cannot group-pin 257 MiB (per-file cap is 256 MiB)");
        void *mid[6]; int fds[6]; int rc[6];
        for (int i = 0; i < 6; i++) {
            fds[i] = open("/dev/pinwheel-pin", O_RDWR);
            mid[i] = region(200 * MiB / PAGE);
            do_reg(fd, 200 + i, mid[i], 200 * MiB);
            rc[i] = do_pin(fds[i], mid[i], 200 * MiB);
        }
        int okc = 0; for (int i = 0; i < 6; i++) okc += rc[i] == 0;
        CHECK(okc == 5 && rc[5] == -EDQUOT, "6 files x 200 MiB group pins: 5 fit, the 6th is refused by the 1 GiB device-wide cap (got %d ok, last rc %d)", okc, rc[5]);
        close(fds[0]); /* releases 200 MiB */
        CHECK(do_pin(fds[5], mid[5], 200 * MiB) == 0, "after one file closes, the refused pin now fits (no counter leaked by the refusals)");
        for (int i = 1; i < 6; i++) close(fds[i]);
    }

    printf("\n%s (%d failure%s)\n", failures ? "SOME TESTS FAILED" : "ALL PASSED", failures, failures == 1 ? "" : "s");
    return failures != 0;
}
