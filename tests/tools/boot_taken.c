/* SPDX-License-Identifier: MIT */
/*
 * fcn_boot_taken: the bootloader (platform/posix/boot_main.c, the same source) linked with
 * -Wl,--wrap=fexecve, so that its exec of the image goes through __wrap_fexecve() below. That
 * starts a process, the taker, which opens the retained cell named in the image's command line
 * (--retained-file) and locks it, and execs only once the taker holds the lock. So another
 * program has taken the cell between fcn_boot's release of its lock and the image's own open,
 * every time, as a program started on the same cell at that moment can now and then
 * (plat_retained.h, THE REMAINING WINDOW). For tests/system/test_boot.py: with an image whose
 * payload is no program, the exec fails, fcn_boot cannot take the cell's lock back
 * (posix_retained_relock()) and must leave the hand-off it wrote in the cell, say that it could
 * not be taken back and end with 42 (boot_main.c, step 6).
 *
 * THE TAKER is a child of fork(), with a new open file description of the cell: a lock of the
 * description fcn_boot released would be fcn_boot's own lock again. Before that open it closes
 * every descriptor of its copy of fcn_boot's table but stderr (where it says why if it cannot
 * take the cell) and its ends of the two pipes, so that it keeps none of fcn_boot's files open,
 * and it holds the lock until the write end of the `hold` pipe is closed. That end is not
 * close-on-exec: an image that did start would inherit it and find the cell in use (the node
 * ends with 1), and after a failed exec it is closed when fcn_boot ends. Then the taker ends,
 * and its lock with it.
 * fcn_boot has one thread, so the child of its fork() may use the C library; it ends with
 * _exit(), which runs no handler of fcn_boot's (the leak check of the sanitizers among them).
 *
 * If the taker cannot take the cell, there is no exec: fexecve() fails with the error, fcn_boot
 * takes its lock back, takes the hand-off back and ends with 42 without the line about the
 * hand-off, and a test that expects that line fails, as it should, instead of passing without
 * the cell taken. Without --retained-file there is no cell to take, and the exec is fcn_boot's.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/file.h>
#include <sys/syscall.h>
#include <unistd.h>

/* The names are fixed by the linker's --wrap convention. */
int __real_fexecve(int fd, char *const argv[], char *const envp[]);
int __wrap_fexecve(int fd, char *const argv[], char *const envp[]);

/* The taker: takes the cell, says so with a byte on `ready`, and holds the cell until `hold`
 * is at its end. */
static _Noreturn void take(const char *path, int ready, int hold)
{
    unsigned char byte = 1U;

    for (int fd = 0; fd < 1024; fd++) {
        if ((fd != STDERR_FILENO) && (fd != ready) && (fd != hold)) {
            (void)close(fd);
        }
    }

    /* Descriptors above those, if fcn_boot had any; close_range() is in Linux since 5.9. */
    (void)syscall(SYS_close_range, 1024U, ~0U, 0U);

    /* Read-only: the taker writes nothing into the cell, it only holds it. */
    const int cell = open(path, O_RDONLY | O_CLOEXEC);

    if ((cell < 0) || (flock(cell, LOCK_EX | LOCK_NB) != 0)) {
        (void)fprintf(stderr, "fcn_boot_taken: the cell %s cannot be taken: %s\n", path,
                      strerror(errno));
        _exit(1);
    }

    if (write(ready, &byte, 1U) != 1) {
        _exit(1);
    }

    (void)close(ready);

    /* 0 once every write end is closed; an error ends the hold early. */
    while (read(hold, &byte, 1U) > 0) {
        /* nothing is written into the pipe */
    }

    _exit(0);
}

int __wrap_fexecve(int fd, char *const argv[], char *const envp[])
{
    const char *path = NULL;
    int ready[2];
    int hold[2];
    unsigned char byte = 0U;

    /* The cell's path, as fcn_boot adds it to the image's command line; none without a cell. */
    for (int i = 0; (argv[i] != NULL) && (argv[i + 1] != NULL); i++) {
        if (strcmp(argv[i], "--retained-file") == 0) {
            path = argv[i + 1];
        }
    }

    if (path == NULL) {
        return __real_fexecve(fd, argv, envp);
    }

    /* Only the write end of `hold` goes to the image. */
    if (pipe2(ready, O_CLOEXEC) != 0) {
        return -1;
    }

    if (pipe(hold) != 0) {
        const int saved = errno;

        (void)close(ready[0]);
        (void)close(ready[1]);
        errno = saved;
        return -1;
    }

    const pid_t taker = (fcntl(hold[0], F_SETFD, FD_CLOEXEC) == 0) ? fork() : -1;

    if (taker == 0) {
        take(path, ready[1], hold[0]);
    }

    int failure = (taker < 0) ? errno : 0;

    (void)close(ready[1]);
    (void)close(hold[0]);

    /* One byte: the taker holds the cell. The end of the pipe: it could not take it, and has
     * said why on stderr. */
    if ((taker > 0) && (read(ready[0], &byte, 1U) != 1)) {
        failure = EBUSY;
    }

    (void)close(ready[0]);

    if (failure != 0) {
        (void)fprintf(stderr, "fcn_boot_taken: the cell %s was not taken: %s\n", path,
                      strerror(failure));
        (void)close(hold[1]);
        errno = failure;
        return -1;
    }

    return __real_fexecve(fd, argv, envp);
}
