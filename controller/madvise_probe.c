#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <limits.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/stat.h>

/* Not guaranteed to be in <sys/syscall.h> on every glibc version. */
#ifndef SYS_pidfd_open
#define SYS_pidfd_open 434
#endif
#ifndef SYS_process_madvise
#define SYS_process_madvise 440
#endif

static long sys_pidfd_open(pid_t pid, unsigned int flags) {
    return syscall(SYS_pidfd_open, pid, flags);
}

static long sys_process_madvise(int pidfd, const struct iovec *iov, size_t vlen,
                                 int advice, unsigned int flags) {
    return syscall(SYS_process_madvise, pidfd, iov, vlen, advice, flags);
}

/* Same technique as controller/pin-mlock.patch: the model is not mapped at
 * file offset 0, so the mapping base is the maps entry's start address
 * minus its own file offset. */
static int find_mapping_base(pid_t pid, const char *resolved_model, unsigned long *base_out) {
    char maps_path[64];
    snprintf(maps_path, sizeof(maps_path), "/proc/%d/maps", pid);
    FILE *f = fopen(maps_path, "r");
    if (!f) { perror("fopen /proc/pid/maps"); return -1; }

    char line[1024];
    while (fgets(line, sizeof(line), f)) {
        unsigned long start, end, offset;
        char path[768] = {0};
        int n = sscanf(line, "%lx-%lx %*s %lx %*s %*s %767[^\n]", &start, &end, &offset, path);
        if (n < 3) continue;
        char *p = path;
        while (*p == ' ') p++;
        if (strcmp(p, resolved_model) == 0) {
            *base_out = start - offset;
            fclose(f);
            return 0;
        }
    }
    fclose(f);
    fprintf(stderr, "model file not found in pid %d's maps (is it mapped yet?)\n", pid);
    return -1;
}

static long count_resident(void *addr, size_t len, long pagesize) {
    size_t npages = (len + pagesize - 1) / pagesize;
    unsigned char *vec = malloc(npages);
    if (!vec) { perror("malloc"); return -1; }
    if (mincore(addr, len, vec) != 0) { perror("mincore"); free(vec); return -1; }
    long resident = 0;
    for (size_t i = 0; i < npages; i++) if (vec[i] & 1) resident++;
    free(vec);
    return resident;
}

int main(int argc, char **argv) {
    if (argc != 6) {
        fprintf(stderr, "usage: %s <pid> <model_file> <file_offset> <length> <pageout|willneed>\n", argv[0]);
        return 1;
    }
    pid_t pid = (pid_t)atol(argv[1]);
    const char *model_file = argv[2];
    unsigned long offset = strtoul(argv[3], NULL, 10);
    unsigned long length = strtoul(argv[4], NULL, 10);
    const char *advice_s = argv[5];

    int advice;
    if (strcmp(advice_s, "pageout") == 0) advice = MADV_PAGEOUT;
    else if (strcmp(advice_s, "willneed") == 0) advice = MADV_WILLNEED;
    else { fprintf(stderr, "advice must be 'pageout' or 'willneed'\n"); return 1; }

    char resolved[PATH_MAX];
    if (!realpath(model_file, resolved)) { perror("realpath"); return 1; }

    long pagesize = sysconf(_SC_PAGESIZE);
    unsigned long aligned_offset = offset - (offset % pagesize);
    unsigned long aligned_length = ((offset + length + pagesize - 1) / pagesize) * pagesize - aligned_offset;

    int fd = open(resolved, O_RDONLY);
    if (fd < 0) { perror("open model file"); return 1; }
    struct stat st;
    if (fstat(fd, &st) != 0) { perror("fstat"); return 1; }
    if ((long)(aligned_offset + aligned_length) > st.st_size) {
        fprintf(stderr, "range exceeds file size (%ld bytes)\n", (long)st.st_size);
        return 1;
    }

    /* Our own read-only mapping of the same file, purely to check residency
     * with mincore(). Page cache residency is a property of the file's
     * pages, not of any one process's mapping, so this reads the same
     * physical pages process_madvise acts on in the target. */
    void *mymap = mmap(NULL, aligned_length, PROT_READ, MAP_SHARED, fd, aligned_offset);
    if (mymap == MAP_FAILED) { perror("mmap"); return 1; }

    long before = count_resident(mymap, aligned_length, pagesize);
    printf("range: offset %lu, length %lu (aligned: %lu, %lu), %lu pages\n",
           offset, length, aligned_offset, aligned_length, aligned_length / (unsigned long)pagesize);
    printf("resident before: %ld / %lu pages\n", before, aligned_length / (unsigned long)pagesize);

    unsigned long target_base;
    if (find_mapping_base(pid, resolved, &target_base) != 0) return 1;

    long pidfd = sys_pidfd_open(pid, 0);
    if (pidfd < 0) { perror("pidfd_open"); return 1; }

    struct iovec iov;
    iov.iov_base = (void *)(target_base + aligned_offset);
    iov.iov_len = aligned_length;

    long ret = sys_process_madvise((int)pidfd, &iov, 1, advice, 0);
    if (ret < 0) {
        fprintf(stderr, "process_madvise(%s) failed: %s (errno %d)\n", advice_s, strerror(errno), errno);
        fprintf(stderr, "needs root or CAP_SYS_NICE against another user's process.\n");
        return 1;
    }
    printf("process_madvise(%s) advised %ld bytes at 0x%lx (target's address space)\n",
           advice_s, ret, (unsigned long)iov.iov_base);

    usleep(200000); /* let reclaim/readahead actually happen before re-checking */

    long after = count_resident(mymap, aligned_length, pagesize);
    printf("resident after:  %ld / %lu pages\n", after, aligned_length / (unsigned long)pagesize);

    munmap(mymap, aligned_length);
    close(fd);
    return 0;
}
