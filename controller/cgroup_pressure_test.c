/* cgroup_pressure_test.c - does the shrinker run when pressure comes
 * from a cgroup limit (memory.max) instead of the whole machine running out?
 *
 * Why this matters: every speed experiment in this project caps memory with
 * a cgroup. The kernel only calls a shrinker for a cgroup's own reclaim if
 * the shrinker is registered as cgroup-aware. This test is run inside a
 * cgroup (the init script moves it there), pins three groups, then eats
 * memory inside the same cgroup until the limit forces reclaim, and reads
 * back which groups the shrinker released and in what order.
 *
 * How it was run (QEMU, kernel built with CONFIG_MEMCG, 1 GiB guest): the init
 * script mounts cgroup2, enables +memory, makes cgroups pw (memory.max=128M)
 * and pwb (no limit), loads the module, then runs
 *   sh -c 'echo $$ > /sys/fs/cgroup/pw/cgroup.procs; exec /cgroup_pressure_test isolation'
 *
 * Modes:
 *   expect_release  pressure in this cgroup must release this cgroup's groups,
 *                   lowest probability first.
 *   isolation       same, and ALSO a second process in a different cgroup holds
 *                   its own pins at a LOWER probability (so they would go first
 *                   if the shrinker ignored cgroups). They must all survive.
 *   expect_none     measure only.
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

static void drop_caches(void) __attribute__((unused));
static void drop_caches(void) {
    int f = open("/proc/sys/vm/drop_caches", O_WRONLY);
    if (f < 0) { perror("drop_caches"); exit(1); }
    if (write(f, "2", 1) != 1) perror("write drop_caches");
    close(f);
}

/* Child for isolation mode: moves itself into the other cgroup, pins three
 * groups there at probability 1 (the lowest anything here has), then waits
 * for the go signal and reports whether each pin survived (UNPIN == 0). */
static void other_cgroup_child(int ready_w, int go_r, int res_w) {
    int cg = open("/sys/fs/cgroup/pwb/cgroup.procs", O_WRONLY);
    char me[32]; int n = snprintf(me, sizeof me, "%d", getpid());
    if (cg < 0 || write(cg, me, n) != n) { perror("join pwb"); _exit(2); }
    close(cg);
    int fd = open("/dev/pinwheel-pin", O_RDWR);
    _Atomic uint64_t *sl = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    void *r[3]; int rc[3];
    for (int i = 0; i < 3; i++) {
        r[i] = region(GROUP_PAGES);
        long slot = do_reg(fd, 11 + i, r[i], GROUP_BYTES);
        atomic_store(&sl[slot], (uint64_t) 1 << PROB_SHIFT);
        if (do_pin(fd, r[i], GROUP_BYTES) != 0) _exit(3);
    }
    char c = 'r'; if (write(ready_w, &c, 1) != 1) _exit(4);
    if (read(go_r, &c, 1) != 1) _exit(5);
    for (int i = 0; i < 3; i++) rc[i] = do_unpin(fd, r[i], GROUP_BYTES);
    if (write(res_w, rc, sizeof rc) != sizeof rc) _exit(6);
    _exit(0);
}

int main(int argc, char **argv) {
    int isolation = argc > 1 && !strcmp(argv[1], "isolation");
    int expect_release = isolation || (argc > 1 && !strcmp(argv[1], "expect_release"));
    int ready[2], go[2], res[2]; pid_t other = 0;
    if (isolation) {
        if (pipe(ready) || pipe(go) || pipe(res)) { perror("pipe"); return 1; }
        other = fork();
        if (other == 0) other_cgroup_child(ready[1], go[0], res[1]);
        char c; if (read(ready[0], &c, 1) != 1) { printf("other cgroup's process failed to set up\n"); return 1; }
        printf("  a second process in a different cgroup holds 3 pins at probability 1\n");
    }
    kfd = open("/dev/kmsg", O_RDONLY | O_NONBLOCK);
    int fd = open("/dev/pinwheel-pin", O_RDWR);
    if (kfd < 0 || fd < 0) { perror("open"); return 1; }
    slots = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (slots == MAP_FAILED) { perror("mmap channel"); return 1; }

    void *g[4]; long slot[4];
    for (int i = 1; i <= 3; i++) {
        g[i] = region(GROUP_PAGES);
        slot[i] = do_reg(fd, i, g[i], GROUP_BYTES);
        CHECK(do_pin(fd, g[i], GROUP_BYTES) == 0, "pin group %d (charged to this cgroup)", i);
    }
    void *u = region(256);
    CHECK(do_pin(fd, u, 256 * PAGE) == 0, "pin one ungrouped range");
    set_prob(slot[1], 300); set_prob(slot[2], 900); set_prob(slot[3], 100);
    printf("  probabilities: group 1 = 300, group 2 = 900, group 3 = 100\n");

    kmsg_mark();
    pid_t pid = fork();
    if (pid == 0) {
        const size_t step = 1UL << 20;
        for (;;) {
            char *p = mmap(NULL, step, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
            if (p == MAP_FAILED) _exit(0);
            memset(p, 1, step);
        }
    }
    int adj = open("/proc/self/oom_score_adj", O_WRONLY);
    if (adj >= 0) { if (write(adj, "-1000", 5) < 0) perror("oom_score_adj"); close(adj); }
    int st = 0; waitpid(pid, &st, 0);
    printf("  hog child %s\n", WIFSIGNALED(st) ? "was OOM-killed at the cgroup limit" : "exited");
    usleep(300000);

    int order[16]; int n = kmsg_released(order, 16);
    show("released order", order, n);
    if (expect_release) {
        CHECK(n >= 1, "cgroup pressure reached the shrinker (%d released)", n);
        int want[3] = { 3, 1, 2 }, ok = 1;
        for (int i = 0; i < n && i < 3; i++) if (order[i] != want[i]) ok = 0;
        CHECK(ok, "release followed ascending probability (3, 1, 2)");
    } else {
        printf("  (measuring only) %d group(s) released under cgroup pressure\n", n);
    }
    if (isolation) {
        char c = 'g'; int rc[3] = { -1, -1, -1 };
        if (write(go[1], &c, 1) != 1 || read(res[0], rc, sizeof rc) != sizeof rc) { printf("  no answer from other cgroup's process\n"); failures++; }
        else {
            CHECK(rc[0] == 0 && rc[1] == 0 && rc[2] == 0, "the other cgroup's 3 pins all survived (UNPIN rc: %d %d %d, 0 = still pinned)", rc[0], rc[1], rc[2]);
        }
        waitpid(other, NULL, 0);
    }
    CHECK(do_unpin(fd, u, 256 * PAGE) == 0, "ungrouped pin untouched");
    printf("\n%s (%d failure%s)\n", failures ? "SOME TESTS FAILED" : "ALL PASSED", failures, failures == 1 ? "" : "s");
    return failures != 0;
}
