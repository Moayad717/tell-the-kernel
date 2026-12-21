/* group_registration_test.c - tests the group-registration ioctls
 * (controller/rust_pinwheel_pin.rs), written alongside them, not after.
 *
 * 1. Registers a few normal, small groups: should all succeed.
 * 2. Tries to register far more than MAX_GROUPS (4096) distinct, tiny
 *    (1 byte) groups: should get refused once the count cap is hit,
 *    proving the entry-count cap works independently of total bytes.
 * 3. Tries to register one single group far bigger than MAX_GROUP_BYTES
 *    (16 GiB): should get refused by the byte cap.
 * 4. Registers a group, unregisters it, confirms unregistering an
 *    unknown group_id fails with ENOENT (not silently "succeeding").
 */
#include <stdio.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <string.h>
#include <sys/ioctl.h>
#include <stdint.h>

struct group_range { uint64_t group_id; uint64_t uaddr; uint64_t len; };
#define PINWHEEL_REGISTER_GROUP _IOW('P', 3, struct group_range)
#define PINWHEEL_UNREGISTER_GROUP _IOW('P', 4, struct group_range)

int main(void) {
    int fd = open("/dev/pinwheel-pin", O_RDWR);
    if (fd < 0) { printf("open failed: %s\n", strerror(errno)); return 1; }

    printf("== step 1: a few normal groups ==\n");
    for (int i = 0; i < 5; i++) {
        struct group_range g = { .group_id = 1000 + i, .uaddr = 0x1000 * i, .len = 4096 };
        int rc = ioctl(fd, PINWHEEL_REGISTER_GROUP, &g);
        printf("register group %d: rc=%d (%s)\n", (int) g.group_id, rc, rc < 0 ? strerror(errno) : "ok");
    }

    printf("== step 2: try to exceed the group-count cap (4096) ==\n");
    long registered = 0;
    for (long i = 0; i < 5000; i++) {
        struct group_range g = { .group_id = 2000000 + i, .uaddr = 0x2000 + i, .len = 1 };
        int rc = ioctl(fd, PINWHEEL_REGISTER_GROUP, &g);
        if (rc < 0) {
            printf("stopped at group #%ld (this is the count cap working): %s\n", i, strerror(errno));
            break;
        }
        registered++;
    }
    printf("total tiny groups successfully registered before refusal: %ld\n", registered);

    printf("== step 2b: free up room under the count cap, so step 3 below tests the BYTE cap specifically, not the count cap again ==\n");
    for (long i = 0; i < registered; i++) {
        struct group_range g = { .group_id = 2000000 + i, .uaddr = 0, .len = 0 };
        ioctl(fd, PINWHEEL_UNREGISTER_GROUP, &g);
    }
    printf("freed %ld groups\n", registered);

    printf("== step 3: try to exceed the byte cap (16 GiB) with one group, with count-cap room free this time ==\n");
    {
        struct group_range g = { .group_id = 999, .uaddr = 0x9000, .len = (uint64_t) 32 * 1024 * 1024 * 1024 };
        int rc = ioctl(fd, PINWHEEL_REGISTER_GROUP, &g);
        printf("register a 32 GiB group: rc=%d (%s)\n", rc, rc < 0 ? strerror(errno) : "ok, THIS WOULD BE A BUG");
    }

    printf("== step 4: unregister a real group, then a fake one ==\n");
    {
        struct group_range g = { .group_id = 1000, .uaddr = 0, .len = 0 };
        int rc = ioctl(fd, PINWHEEL_UNREGISTER_GROUP, &g);
        printf("unregister real group 1000: rc=%d (%s)\n", rc, rc < 0 ? strerror(errno) : "ok");
        struct group_range fake = { .group_id = 0xDEADBEEF, .uaddr = 0, .len = 0 };
        rc = ioctl(fd, PINWHEEL_UNREGISTER_GROUP, &fake);
        printf("unregister a group_id that was never registered: rc=%d (%s, correct is ENOENT)\n",
               rc, rc < 0 ? strerror(errno) : "ok, THIS WOULD BE A BUG");
    }

    return 0;
}
