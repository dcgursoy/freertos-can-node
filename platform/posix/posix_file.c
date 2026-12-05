/* SPDX-License-Identifier: MIT */
/* The open file description of a locked file's mapping; posix_file.h says why. */
#include "posix_file.h"

#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

int posix_file_open_for_mapping(const char *path, int locked_fd)
{
    struct stat locked;
    struct stat opened;
    int fd = open(path, O_RDWR | O_CLOEXEC);

    if (fd >= 0) {
        int saved = 0;

        if ((fstat(locked_fd, &locked) != 0) || (fstat(fd, &opened) != 0)) {
            saved = errno;
        } else if ((opened.st_dev != locked.st_dev) || (opened.st_ino != locked.st_ino)) {
            saved = ESTALE;
        } else {
            /* the same file */
        }

        if (saved != 0) {
            (void)close(fd);
            fd = -1;
            errno = saved;
        }
    }

    return fd;
}
