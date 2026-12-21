/* pin_dos_test.c - the real, confirmed DoS this module had before the
 * 2026-12-01 fix (docs/research-log.md): the 256 MiB cap was per open file
 * descriptor, not per user/device, so an unprivileged caller could blow
 * well past it by opening the device many times. Kept as a regression
 * test, not a one-off: run it after any future change to pin()'s cap
 * logic. With the fix in place, this stops at MAX_TOTAL_PINNED_PAGES
 * (1 GiB) instead of running away.
 *
 * Each iteration: open a fresh fd, mmap+touch ~CHUNK_MIB of anonymous
 * memory, PIN all of it through that fd. Every single pin stays safely
 * under the per-fd 256 MiB cap, but nothing stops doing this over and
 * over on new fds. If the kernel has no device-wide limit, total pinned
 * memory (unswappable, unreclaimable) grows without bound until the
 * machine runs out of real memory.
 *
 * Usage: dos_test <chunk_mib> <iterations>
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <sys/mman.h>
#include <sys/ioctl.h>
#include <sys/sysinfo.h>
#include <stdint.h>

struct pin_range { uint64_t uaddr; uint64_t len; };
#define PINWHEEL_PIN  _IOW('P', 1, struct pin_range)
#define PINWHEEL_UNPIN _IOW('P', 2, struct pin_range)

static void print_meminfo(const char *label) {
    struct sysinfo si;
    sysinfo(&si);
    printf("[%s] freeram=%lu MiB availram=%lu MiB\n",
           label, si.freeram / (1024*1024), si.freeram / (1024*1024));
}

int main(int argc, char **argv) {
    long chunk_mib = argc > 1 ? atol(argv[1]) : 64;
    long iterations = argc > 2 ? atol(argv[2]) : 20;
    size_t chunk_bytes = (size_t) chunk_mib * 1024 * 1024;

    printf("dos_test: %ld fds, %ld MiB each, %ld MiB total if unbounded\n",
           iterations, chunk_mib, chunk_mib * iterations);
    print_meminfo("start");

    long total_pinned_mib = 0;
    for (long i = 0; i < iterations; i++) {
        int fd = open("/dev/pinwheel-pin", O_RDWR);
        if (fd < 0) { printf("iter %ld: open failed: %s\n", i, strerror(errno)); break; }

        void *m = mmap(NULL, chunk_bytes, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (m == MAP_FAILED) { printf("iter %ld: mmap failed: %s\n", i, strerror(errno)); close(fd); break; }
        memset(m, 0x42, chunk_bytes); /* fault every page in so GUP can pin it */

        struct pin_range r = { (uint64_t)(uintptr_t) m, (uint64_t) chunk_bytes };
        int rc = ioctl(fd, PINWHEEL_PIN, &r);
        if (rc < 0) {
            printf("iter %ld: PIN failed (this is the cap working): %s\n", i, strerror(errno));
            munmap(m, chunk_bytes);
            close(fd);
            break;
        }
        total_pinned_mib += chunk_mib;
        printf("iter %ld: pinned %ld MiB on a fresh fd, running total %ld MiB (single-fd cap is 256 MiB)\n",
               i, chunk_mib, total_pinned_mib);
        /* deliberately leak fd and mapping: this models many independent
         * processes/opens, not one process cleaning up after itself */
    }

    print_meminfo("end");
    printf("dos_test: total successfully pinned across all fds: %ld MiB\n", total_pinned_mib);
    return 0;
}
