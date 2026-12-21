/* pin_security_test.c - what can a second, unprivileged user of /dev/pinwheel-pin do
 * to the first one? Written to be run twice: on the module as it was measured in 
 * ("open"), and on the hardened module ("hardened"). See docs/security-threat-model.md.
 *
 * Run as root (the device mode is set to 666 first, as the sweep scripts do). Root
 * plays the legitimate controller. A child drops to uid 65534 (nobody) and plays an
 * unrelated local user who can open the device because its mode allows everyone.
 *
 *   F1  nobody unregisters a group that root registered
 *   F2  nobody switches the shrinker's valve (how every client's pins are released)
 *   F3  nobody reads and writes root's probability-channel slot (shared on purpose)
 *   F4  nobody exhausts the device-wide pin cap, so root's own pin fails  (--cap-test)
 *   C1  control: nobody unregisters its own group             (must always work)
 *   C2  control: root (CAP_SYS_ADMIN) unregisters nobody's group (must always work)
 *   C3  control: nobody sets the valve to the value it already has (must always work)
 *   C4  nobody unregisters an orphan, a group whose registering file was closed
 *
 * usage: pin_security_test open|hardened [--cap-test]
 *   open      prints what nobody can do; exit 0
 *   hardened  expects F1 and F2 to be refused with EPERM and every control to work;
 *             F3 and F4 are known limits, reported as such. Exit 1 on any surprise.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

struct group_range { uint64_t group_id; uint64_t uaddr; uint64_t len; };
struct pin_range { uint64_t uaddr; uint64_t len; };
#define PIN _IOW('P', 1, struct pin_range)
#define UNPIN _IOW('P', 2, struct pin_range)
#define REGISTER_GROUP _IOW('P', 3, struct group_range)
#define UNREGISTER_GROUP _IOW('P', 4, struct group_range)
#define VALVE _IOW('P', 6, uint64_t)
#define CHANNEL_BYTES (8 * 4096) /* 4096 slots of 8 bytes */
#define DEV "/dev/pinwheel-pin"

static int hardened;
static int failures;

static void verdict(const char *id, const char *what, int rc, int err, int expect_refused, int known_limit) {
    const char *outcome = rc < 0 ? strerror(err) : "allowed";
    const char *tag;
    if (known_limit) tag = rc < 0 ? "refused" : "KNOWN LIMIT (allowed)";
    else if (!expect_refused) tag = rc >= 0 ? "ok (control)" : "FAIL (control)";
    else if (!hardened) tag = rc < 0 ? "refused" : "VULNERABLE";
    else tag = (rc < 0 && err == EPERM) ? "PASS" : "FAIL";
    if (hardened && !known_limit && !strncmp(tag, "FAIL", 4)) failures++;
    printf("  %-3s %-62s -> %-22s %s\n", id, what, outcome, tag);
    fflush(stdout);
}

static int try_unreg(int fd, uint64_t id, int *err) {
    struct group_range g = { id, 0, 0 };
    int rc = ioctl(fd, UNREGISTER_GROUP, &g);
    *err = errno;
    return rc;
}

static long reg(int fd, uint64_t id, void *addr) {
    struct group_range g = { id, (uint64_t)(uintptr_t) addr, 4096 };
    return ioctl(fd, REGISTER_GROUP, &g);
}

/* the unprivileged side. Writes its results to the terminal, reports slot of root's group through a pipe */
static void nobody(int root_slot, int pipe_wr, int ack_rd, int cap_test) {
    if (setgid(65534) || setuid(65534)) { perror("drop to nobody"); _exit(2); }
    if (getuid() != 65534) { fprintf(stderr, "still uid %d\n", getuid()); _exit(2); }
    int fd = open(DEV, O_RDWR);
    if (fd < 0) { printf("  nobody cannot open the device: %s (mode too strict for this test)\n", strerror(errno)); _exit(2); }
    int rc, err;

    /* F3: the probability channel is one shared page set for every opener */
    volatile uint64_t *chan = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (chan == MAP_FAILED) {
        verdict("F3", "nobody maps the probability channel read-write", -1, errno, 1, 1);
    } else {
        uint64_t seen = chan[root_slot];
        chan[root_slot] = 0xDEAD0000BEEFULL;
        int wrote = chan[root_slot] == 0xDEAD0000BEEFULL;
        char msg[96];
        snprintf(msg, sizeof msg, "nobody reads (%#llx) and overwrites root's slot %d", (unsigned long long) seen, root_slot);
        verdict("F3", msg, wrote ? 0 : -1, EPERM, 1, 1);
        if (write(pipe_wr, "w", 1) != 1) _exit(2);
        char ack; /* wait until root has looked, before anything else can change the slot */
        if (read(ack_rd, &ack, 1) != 1) _exit(2);
    }

    rc = try_unreg(fd, 7001, &err);
    verdict("F1", "nobody unregisters a group registered by root", rc, err, 1, 0);

    uint64_t unit = 1; /* the page-counting valve, which drains pins in about one pass */
    rc = ioctl(fd, VALVE, &unit); err = errno;
    verdict("F2", "nobody switches the valve to counting pages", rc, err, 1, 0);

    unit = 0; /* the value the module starts with */
    rc = ioctl(fd, VALVE, &unit); err = errno;
    verdict("C3", "nobody sets the valve to the value it already has", rc, err, 0, 0);

    /* controls */
    static char own[4096] __attribute__((aligned(4096)));
    long s = reg(fd, 7100, own);
    rc = s < 0 ? -1 : try_unreg(fd, 7100, &err);
    if (s < 0) err = errno;
    verdict("C1", "nobody registers and unregisters its own group", rc, err, 0, 0);

    /* group for root to remove later (C2) */
    static char other[4096] __attribute__((aligned(4096)));
    if (reg(fd, 7200, other) < 0) printf("  setup: nobody could not register group 7200\n");
    /* orphan: nobody registers a group on a second file and closes that file */
    int fd2 = open(DEV, O_RDWR);
    static char orphan[4096] __attribute__((aligned(4096)));
    if (fd2 < 0 || reg(fd2, 7300, orphan) < 0) printf("  setup: orphan group failed\n");
    close(fd2);
    rc = try_unreg(fd, 7300, &err);
    verdict("C4", "nobody unregisters an orphan (registering file closed)", rc, err, 0, 0);

    if (cap_test) {
        /* F4: fill the device-wide 1 GiB pin cap with anonymous memory. One file may pin at
         * most 256 MiB, so use several files, 64 MiB pieces, four pieces per file. */
        size_t piece = 64UL << 20;
        long pinned = 0;
        for (int i = 0; i < 20; i++) {
            if (i % 4 == 0 && i > 0) { fd = open(DEV, O_RDWR); if (fd < 0) break; }
            void *p = mmap(NULL, piece, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_POPULATE, -1, 0);
            if (p == MAP_FAILED) break;
            struct pin_range r = { (uint64_t)(uintptr_t) p, piece };
            if (ioctl(fd, PIN, &r)) break;
            pinned++;
        }
        printf("  F4  nobody pinned %ld MiB before the device said no\n", pinned * 64);
        fflush(stdout);
        /* stays open: the pins live as long as this file. Tell root to try. */
        if (write(pipe_wr, "c", 1) != 1) _exit(2);
        pause(); /* root kills this process once it has tried */
    }
    _exit(0);
}

int main(int argc, char **argv) {
    if (argc < 2 || (strcmp(argv[1], "open") && strcmp(argv[1], "hardened"))) {
        fprintf(stderr, "usage: %s open|hardened [--cap-test]\n", argv[0]);
        return 2;
    }
    hardened = !strcmp(argv[1], "hardened");
    int cap_test = argc > 2 && !strcmp(argv[2], "--cap-test");
    if (geteuid() != 0) { fprintf(stderr, "run as root\n"); return 2; }
    chmod(DEV, 0666);

    int fd = open(DEV, O_RDWR);
    if (fd < 0) { perror("open " DEV); return 2; }
    static char mine[4096] __attribute__((aligned(4096)));
    long slot = reg(fd, 7001, mine);
    if (slot < 0) { perror("root registers 7001"); return 2; }
    printf("== pin_security_test %s: root registered group 7001 (slot %ld); a child plays uid 65534 ==\n", argv[1], slot);
    fflush(stdout);

    int pfd[2], afd[2];
    if (pipe(pfd) || pipe(afd)) return 2;
    pid_t pid = fork();
    if (pid == 0) {
        close(pfd[0]); close(afd[1]);
        nobody((int) slot, pfd[1], afd[0], cap_test);
    }
    close(pfd[1]); close(afd[0]);
    char c;
    /* root's view of F3: did the write by nobody reach root's own mapping of the same channel? */
    volatile uint64_t *chan = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    while (read(pfd[0], &c, 1) == 1) {
        if (c == 'w') {
            if (chan != MAP_FAILED)
                printf("  F3b root sees its own slot %ld = %#llx, written by nobody\n", slot, (unsigned long long) chan[slot]);
            if (write(afd[1], "a", 1) != 1) return 2;
        }
        if (c == 'c') break;
    }
    if (cap_test) {
        static char big[1 << 20] __attribute__((aligned(4096)));
        struct pin_range r = { (uint64_t)(uintptr_t) big, sizeof big };
        int rc = ioctl(fd, PIN, &r);
        verdict("F4", "root pins 1 MiB after nobody filled the cap", rc, errno, 1, 1);
        kill(pid, 15);
    }
    int st = 0;
    waitpid(pid, &st, 0);
    if (!(cap_test && WIFSIGNALED(st)) && (!WIFEXITED(st) || WEXITSTATUS(st) != 0)) { printf("  the unprivileged child failed (status %d)\n", st); return 2; }

    int rc, err;
    rc = try_unreg(fd, 7200, &err);
    verdict("C2", "root (CAP_SYS_ADMIN) unregisters nobody's group", rc, err, 0, 0);
    if (hardened) {
        rc = try_unreg(fd, 7001, &err);
        verdict("C0", "root unregisters its own group", rc, err, 0, 0);
    }

    if (hardened) printf("%s\n", failures ? "RESULT: FAIL" : "RESULT: PASS (F3, F4 are documented limits, not fixed)");
    return failures ? 1 : 0;
}
