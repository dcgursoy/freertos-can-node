/* SPDX-License-Identifier: MIT */
/* The descriptors a holder keeps; held_files.h says why. */
#include "held_files.h"

#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

void held_files_choose(held_files_t *files, int also)
{
    for (int fd = 0; fd < HELD_DESCRIPTORS; fd++) {
        struct stat info;

        files->keep[fd] =
            ((fd == also) || ((fstat(fd, &info) == 0) && S_ISREG(info.st_mode))) ? 1U : 0U;
    }
}

__attribute__((no_sanitize("address", "undefined"))) void
held_files_close_others(const held_files_t *files)
{
    for (int fd = 0; fd < HELD_DESCRIPTORS; fd++) {
        if (files->keep[fd] == 0U) {
            (void)syscall(SYS_close, fd);
        }
    }

    /* If close_range() is missing (Linux before 5.9), descriptors above these stay open; the
     * programs under test have none. */
    (void)syscall(SYS_close_range, (unsigned int)HELD_DESCRIPTORS, ~0U, 0U);
}
