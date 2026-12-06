/* SPDX-License-Identifier: MIT */
/*
 * fcn_boot_held: the bootloader (platform/posix/boot_main.c, the same source) linked with
 * -Wl,--wrap=fexecve, so that its exec of the image goes through __wrap_fexecve() below. That
 * keeps the bootloader's old memory map and its descriptors of the flash file and of the retained
 * cell alive past the exec, every time, as a process that reads /proc/<pid>/stat or
 * /proc/<pid>/maps of the bootloader at the moment of its exec does now and then for the map,
 * and one that reads /proc/<pid>/fd or /proc/<pid>/fdinfo does for a descriptor
 * (docs/bug-log.md, 010): it starts a process that shares the memory map (clone() with
 * CLONE_VM), keeps its copies of those descriptors (held_files.h) and holds both until the image
 * has ended. The open file descriptions that the bootloader locked then exist while the image
 * opens and locks both files, so the image can lock them only if the bootloader released its
 * locks before the exec (posix_flash_unlock(), posix_retained_unlock()). For
 * tests/system/test_boot.py.
 *
 * THE HOLDER is a process of its own (no CLONE_THREAD, and no CLONE_FILES: its descriptor table
 * is a copy of the bootloader's) that shares the bootloader's memory map. It closes every
 * descriptor of its copy but those of regular files and the read end of a pipe
 * (held_files_close_others()), and reads from the pipe until its write end is closed. The write end
 * is not close-on-exec: the image inherits it, and it is closed when the image ends (or when the
 * bootloader ends, if the exec failed). Then the holder ends, and the old memory map with it.
 * The holder runs on a stack of its own in the shared map but with the bootloader's thread
 * pointer, so the C library's and the sanitizers' per-thread state it would see is the
 * bootloader's, which goes on running until its exec: the holder makes raw system calls only,
 * and the sanitizers do not instrument it. That holds for AddressSanitizer and
 * UndefinedBehaviorSanitizer only: ThreadSanitizer intercepts clone() itself and cannot run the
 * holder, so a ThreadSanitizer build has no fcn_boot_held (tests/tools/CMakeLists.txt).
 *
 * If the holder cannot be started, there is no exec: fexecve() fails with the error, and the
 * bootloader ends with 42. A test that expects the image to run then fails, as it should,
 * instead of passing without the old memory map held.
 */
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "held_files.h"

/* The names are fixed by the linker's --wrap convention. */
int __real_fexecve(int fd, char *const argv[], char *const envp[]);
int __wrap_fexecve(int fd, char *const argv[], char *const envp[]);

#define HOLDER_STACK_SIZE (64U * 1024U)

static _Alignas(16) unsigned char s_stack[HOLDER_STACK_SIZE];
static int s_read_end = -1;  /* the pipe's read end, as the holder's copy of the table has it */
static held_files_t s_files; /* the descriptors the holder keeps */

__attribute__((no_sanitize("address", "undefined"))) static int hold(void *unused)
{
    unsigned char byte = 0U;

    (void)unused;

    /* The holder's copy of the write end among them: else the read below would never end. */
    held_files_close_others(&s_files);

    /* 0 once every write end is closed. An error ends the hold early as well (only a signal
     * with a handler could interrupt the read, and none reaches the holder). */
    while (syscall(SYS_read, s_read_end, &byte, 1U) > 0) {
        /* nothing is written into the pipe */
    }

    return 0;
}

int __wrap_fexecve(int fd, char *const argv[], char *const envp[])
{
    int ends[2];

    if (pipe(ends) != 0) {
        const int saved = errno;

        (void)fprintf(stderr, "fcn_boot_held: pipe: %s\n", strerror(saved));
        errno = saved;
        return -1;
    }

    s_read_end = ends[0];
    held_files_choose(&s_files, ends[0]);

    /* Only the write end goes to the image. */
    if ((fcntl(ends[0], F_SETFD, FD_CLOEXEC) != 0) ||
        (clone(hold, s_stack + sizeof(s_stack), CLONE_VM | SIGCHLD, NULL) < 0)) {
        const int saved = errno;

        (void)close(ends[0]);
        (void)close(ends[1]);
        (void)fprintf(stderr, "fcn_boot_held: the old memory map cannot be held: %s\n",
                      strerror(saved));
        errno = saved;
        return -1;
    }

    (void)close(ends[0]);
    return __real_fexecve(fd, argv, envp);
}
