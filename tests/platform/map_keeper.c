/* SPDX-License-Identifier: MIT */
/* The keeper of the platform tests; map_keeper.h says what it is for. */
#include "map_keeper.h"

#include <errno.h>
#include <sys/stat.h>
#include <unistd.h>

/* Descriptors a keeper closes: more than a test process here ever has open. */
#define KEEPER_DESCRIPTORS 1024

bool map_keeper_prepare(map_keeper_t *keeper)
{
    bool ok = (pipe(keeper->let_go) == 0);

    if (ok && (pipe(keeper->gone) != 0)) {
        (void)close(keeper->let_go[0]);
        (void)close(keeper->let_go[1]);
        ok = false;
    }

    return ok;
}

/* Whether the keeper keeps its copy of `fd`: one of a regular file, if it keeps descriptors. */
static bool kept(int fd, bool descriptors)
{
    struct stat info;

    return descriptors && (fstat(fd, &info) == 0) && S_ISREG(info.st_mode);
}

static pid_t fork_keeper(const map_keeper_t *keeper, bool descriptors)
{
    int ready[2];
    pid_t pid = -1;

    if (pipe(ready) == 0) {
        pid = fork();

        if (pid == 0) {
            char byte = 0;

            /* Only the kept descriptors and the mappings refer to the files from here on. The
             * write end of let_go goes as well, so that the test's is the last one; the write
             * end of gone stays open until this process ends. The write end of ready goes last:
             * its end of file tells the caller that every other descriptor is closed. */
            for (int fd = 0; fd < KEEPER_DESCRIPTORS; fd++) {
                if ((fd != keeper->let_go[0]) && (fd != keeper->gone[1]) && (fd != ready[1]) &&
                    !kept(fd, descriptors)) {
                    (void)close(fd);
                }
            }

            (void)close(ready[1]);

            while (read(keeper->let_go[0], &byte, 1U) > 0) {
                /* nothing is written into the pipe */
            }

            _exit(0);
        }

        (void)close(ready[1]);

        if (pid > 0) {
            char byte = 0;
            ssize_t got;

            /* Until the keeper has closed the descriptors it does not keep: before that, its
             * copy of a locked descriptor would keep the lock alive for a moment in a test of
             * the mappings only. */
            do {
                got = read(ready[0], &byte, 1U);
            } while ((got > 0) || ((got < 0) && (errno == EINTR)));
        }

        (void)close(ready[0]);
    }

    return pid;
}

pid_t map_keeper_fork(const map_keeper_t *keeper)
{
    return fork_keeper(keeper, true);
}

pid_t map_keeper_fork_mappings(const map_keeper_t *keeper)
{
    return fork_keeper(keeper, false);
}

bool map_keeper_end(const map_keeper_t *keeper)
{
    char byte = 0;

    /* The last write end of let_go: every keeper's read ends. Then this process's own write
     * end of gone, so that the read below ends when the last keeper has. */
    (void)close(keeper->let_go[1]);
    (void)close(keeper->let_go[0]);
    (void)close(keeper->gone[1]);

    const bool gone = (read(keeper->gone[0], &byte, 1U) == 0);

    (void)close(keeper->gone[0]);
    return gone;
}
