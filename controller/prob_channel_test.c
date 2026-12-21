/* prob_channel_test.c - tests the probability channel in
 * controller/rust_pinwheel_pin.rs: a shared-memory array, one 8-byte slot
 * per registered group, mapped read-write into every process that opens
 * the device. Updates are plain atomic compare-and-swap loops against
 * that shared memory, no ioctl, no syscall at all.
 *
 * Wire format (must match the kernel module's own PROB_DEADLINE_BITS):
 *   combined = (probability_u16 << 48) | (deadline_ns & 0xFFFFFFFFFFFF)
 * Comparing `combined` as a plain unsigned integer compares probability
 * first, deadline second, so "CAS in my value only if it's bigger than
 * what's there" already IS the max-merge rule several concurrent writers
 * need: nobody's claim is ever overwritten by a lower-priority one.
 *
 * Three things tested:
 *   1. Deterministic ordering: a lower claim after a higher one must not
 *      regress it; a higher claim after a lower one must win.
 *   2. Real concurrency: many separate processes hammering the SAME slot
 *      at once, each reporting its own attempts over a pipe, so the
 *      parent can independently compute the true maximum and check the
 *      slot converged to exactly that, not to whichever process happened
 *      to run last.
 *   3. Speed: the same number of updates done as (a) shared-memory CAS
 *      loops and (b) ioctl round trips, timed separately, so "no syscall
 *      per update" is a measured number, not just a claim.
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
#include <time.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
#include <sys/wait.h>

struct group_range { uint64_t group_id; uint64_t uaddr; uint64_t len; };
#define PINWHEEL_REGISTER_GROUP _IOW('P', 3, struct group_range)
#define PINWHEEL_UNREGISTER_GROUP _IOW('P', 4, struct group_range)

#define PROB_DEADLINE_BITS 48
#define PROB_DEADLINE_MASK ((1ULL << PROB_DEADLINE_BITS) - 1)
#define PROB_SLOT_BYTES 8
#define MAX_GROUPS 4096
#define PROB_SLOTS_PER_PAGE (4096 / PROB_SLOT_BYTES)
#define PROB_PAGES ((MAX_GROUPS + PROB_SLOTS_PER_PAGE - 1) / PROB_SLOTS_PER_PAGE)
#define CHANNEL_BYTES (PROB_PAGES * 4096)

static uint64_t combine(uint16_t prob, uint64_t deadline_ns) {
    return ((uint64_t) prob << PROB_DEADLINE_BITS) | (deadline_ns & PROB_DEADLINE_MASK);
}
static uint16_t decode_prob(uint64_t v) { return (uint16_t)(v >> PROB_DEADLINE_BITS); }
static uint64_t decode_deadline(uint64_t v) { return v & PROB_DEADLINE_MASK; }

/* Pure memory, no syscall: the whole point of this channel. */
static void claim(_Atomic uint64_t *slot, uint16_t prob, uint64_t deadline_ns) {
    uint64_t want = combine(prob, deadline_ns);
    uint64_t old = atomic_load_explicit(slot, memory_order_relaxed);
    while (want > old) {
        if (atomic_compare_exchange_weak_explicit(slot, &old, want,
                memory_order_relaxed, memory_order_relaxed)) {
            break;
        }
    }
}

static long long now_ns(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long) ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

int main(void) {
    int fd = open("/dev/pinwheel-pin", O_RDWR);
    if (fd < 0) { printf("open failed: %s\n", strerror(errno)); return 1; }

    struct group_range g = { .group_id = 42, .uaddr = 0x1000, .len = 4096 };
    long slot = ioctl(fd, PINWHEEL_REGISTER_GROUP, &g);
    if (slot < 0) { printf("register failed: %s\n", strerror(errno)); return 1; }
    printf("registered group 42 at slot %ld\n", slot);

    void *base = mmap(NULL, CHANNEL_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (base == MAP_FAILED) { printf("mmap failed: %s\n", strerror(errno)); return 1; }
    printf("mmap ok, %d bytes (%d pages)\n", CHANNEL_BYTES, PROB_PAGES);

    _Atomic uint64_t *slots = (_Atomic uint64_t *) base;
    _Atomic uint64_t *my_slot = &slots[slot];

    printf("\n== test 1: deterministic ordering, no syscalls used for any of these ==\n");
    claim(my_slot, 50, 1000);
    uint64_t v1 = atomic_load(my_slot);
    printf("after claim(50, 1000): prob=%u deadline=%lu (expect 50, 1000)\n", decode_prob(v1), decode_deadline(v1));

    claim(my_slot, 30, 2000); /* lower priority: must NOT win */
    uint64_t v2 = atomic_load(my_slot);
    printf("after claim(30, 2000) [lower, must not win]: prob=%u deadline=%lu (expect still 50, 1000)\n", decode_prob(v2), decode_deadline(v2));
    if (decode_prob(v2) != 50 || decode_deadline(v2) != 1000) { printf("FAIL: lower claim regressed the slot\n"); return 1; }

    claim(my_slot, 80, 500); /* higher priority: must win */
    uint64_t v3 = atomic_load(my_slot);
    printf("after claim(80, 500) [higher, must win]: prob=%u deadline=%lu (expect 80, 500)\n", decode_prob(v3), decode_deadline(v3));
    if (decode_prob(v3) != 80 || decode_deadline(v3) != 500) { printf("FAIL: higher claim did not win\n"); return 1; }
    printf("test 1 PASSED\n");

    printf("\n== test 2: real concurrency, %d processes hammering the same slot ==\n", 6);
    atomic_store(my_slot, 0);
    const int N_PROC = 6, N_CLAIMS = 2000;
    int pipefd[2];
    if (pipe(pipefd) < 0) { perror("pipe"); return 1; }
    uint16_t true_max_prob = 0; uint64_t true_max_deadline = 0;

    for (int p = 0; p < N_PROC; p++) {
        pid_t pid = fork();
        if (pid == 0) {
            close(pipefd[0]);
            unsigned seed = (unsigned) getpid();
            uint16_t local_best_prob = 0; uint64_t local_best_deadline = 0;
            for (int i = 0; i < N_CLAIMS; i++) {
                uint16_t prob = rand_r(&seed) % 65536;
                uint64_t deadline = rand_r(&seed) % 1000000;
                claim(my_slot, prob, deadline);
                uint64_t combined = combine(prob, deadline);
                uint64_t best_combined = combine(local_best_prob, local_best_deadline);
                if (combined > best_combined) { local_best_prob = prob; local_best_deadline = deadline; }
            }
            struct { uint16_t prob; uint64_t deadline; } report = { local_best_prob, local_best_deadline };
            if (write(pipefd[1], &report, sizeof(report)) != sizeof(report)) _exit(2);
            close(pipefd[1]);
            _exit(0);
        }
    }
    close(pipefd[1]);
    for (int p = 0; p < N_PROC; p++) {
        struct { uint16_t prob; uint64_t deadline; } report;
        ssize_t r = read(pipefd[0], &report, sizeof(report));
        if (r != sizeof(report)) { printf("FAIL: short read from child %d\n", p); return 1; }
        if (combine(report.prob, report.deadline) > combine(true_max_prob, true_max_deadline)) {
            true_max_prob = report.prob; true_max_deadline = report.deadline;
        }
    }
    for (int p = 0; p < N_PROC; p++) wait(NULL);
    close(pipefd[0]);

    uint64_t final_val = atomic_load(my_slot);
    printf("true max among all %d x %d attempted claims: prob=%u deadline=%lu\n", N_PROC, N_CLAIMS, true_max_prob, true_max_deadline);
    printf("slot's actual final value:                   prob=%u deadline=%lu\n", decode_prob(final_val), decode_deadline(final_val));
    if (decode_prob(final_val) != true_max_prob || decode_deadline(final_val) != true_max_deadline) {
        printf("FAIL: slot did not converge to the true maximum across %d concurrent processes\n", N_PROC);
        return 1;
    }
    printf("test 2 PASSED: %d concurrent processes, %d claims each, slot converged to the exact true maximum\n", N_PROC, N_CLAIMS);

    printf("\n== test 3: speed, shared-memory CAS vs ioctl round trip, %d iterations each ==\n", 200000);
    const int N = 200000;
    long long t0 = now_ns();
    for (int i = 0; i < N; i++) claim(my_slot, (uint16_t)(i % 65536), (uint64_t) i);
    long long t1 = now_ns();
    double shm_ns_per_op = (double)(t1 - t0) / N;

    struct group_range fake = { .group_id = 0xFFFFFFFFULL, .uaddr = 0, .len = 0 };
    long long t2 = now_ns();
    for (int i = 0; i < N; i++) ioctl(fd, PINWHEEL_UNREGISTER_GROUP, &fake); /* cheap, always ENOENT, still a real syscall + ioctl dispatch round trip */
    long long t3 = now_ns();
    double ioctl_ns_per_op = (double)(t3 - t2) / N;

    printf("shared-memory CAS update: %.1f ns/op\n", shm_ns_per_op);
    printf("ioctl round trip:        %.1f ns/op\n", ioctl_ns_per_op);
    printf("speedup: %.1fx\n", ioctl_ns_per_op / shm_ns_per_op);

    return 0;
}
