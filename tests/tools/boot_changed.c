/* SPDX-License-Identifier: MIT */
/*
 * fcn_boot_changed: the bootloader (platform/posix/boot_main.c, the same source) linked with
 * -Wl,--wrap=memfd_create, so that the one memfd_create() of its jump goes through
 * __wrap_memfd_create() below. load_payload() calls it after select has validated the slot and
 * the header has been read back, and before the first read of the payload: the window in which
 * another process can change the flash file (its lock is advisory). When the environment names
 * a flash file and an address in it (FCN_BOOT_CHANGE_FLASH, FCN_BOOT_CHANGE_AT, in C notation),
 * the wrapper inverts the lowest bit of the byte at that address with a pwrite() into the file,
 * as such a process would; fcn_boot's MAP_SHARED mapping of the file sees the change at once.
 * For tests/python/test_boot_jump.py: fcn_boot must find that the copy's SHA-256 is not the one
 * the header names and end with 42 without starting it (boot_main.c, step 4). Without the two
 * variables nothing is changed, and the program is fcn_boot.
 *
 * If the change cannot be made, memfd_create() fails with the error, and fcn_boot ends with 42
 * and "memfd_create: ..." on stderr: a test that expects the line about the changed payload
 * fails, as it should, instead of passing without the change made.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

/* The names are fixed by the linker's --wrap convention. */
int __real_memfd_create(const char *name, unsigned int flags);
int __wrap_memfd_create(const char *name, unsigned int flags);

/* Invert bit 0 of the byte at `address` of the file at `path`: 0, or -1 with errno set. */
static int change_byte(const char *path, const char *address)
{
    char *end = NULL;
    unsigned char byte = 0U;

    errno = 0;
    const unsigned long long at = strtoull(address, &end, 0);

    if ((errno != 0) || (end == address) || (*end != '\0') ||
        (at > (unsigned long long)INT32_MAX)) {
        errno = EINVAL;
        return -1;
    }

    const int fd = open(path, O_RDWR | O_CLOEXEC);

    if (fd < 0) {
        return -1;
    }

    int result = -1;

    if (pread(fd, &byte, 1U, (off_t)at) == 1) {
        byte ^= 0x01U;

        if (pwrite(fd, &byte, 1U, (off_t)at) == 1) {
            result = 0;
        }
    }

    if (result != 0) {
        const int saved = (errno != 0) ? errno : EIO;

        (void)close(fd);
        errno = saved;
        return -1;
    }

    return close(fd);
}

int __wrap_memfd_create(const char *name, unsigned int flags)
{
    const char *const path = getenv("FCN_BOOT_CHANGE_FLASH");
    const char *const address = getenv("FCN_BOOT_CHANGE_AT");

    if ((path != NULL) && (address != NULL)) {
        if (change_byte(path, address) != 0) {
            const int saved = errno;

            (void)fprintf(stderr, "fcn_boot_changed: byte %s of %s not changed\n", address, path);
            errno = saved;
            return -1;
        }
    }

    return __real_memfd_create(name, flags);
}
