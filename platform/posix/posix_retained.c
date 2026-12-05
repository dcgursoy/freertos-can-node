/* SPDX-License-Identifier: MIT */
/*
 * The retained-RAM cell of the host build: plat_retained.h says what it holds and why, and
 * posix_retained.h what each function does. This comment says how the file stands in for RAM.
 * What a start does with the cell it finds (judge, seal, the hand-off, the reason it leaves) is
 * the same on every platform and lives in platform/common/retained_cell.c; this file opens,
 * locks and maps the file, and hands the mapping to it.
 *
 * THE FILE IS THE RAM. The cell is mapped with MAP_SHARED, so every store to it lands in the
 * kernel's page cache at once and is seen by the next process that opens the file, whether or
 * not this one exits normally: _exit() in plat_reset() loses nothing, and no msync() is needed.
 * Only a crash of the host's kernel could lose the stores, and that is a loss of supply anyway.
 *
 * A TORN WRITE IS A POWER-ON. plat_reset() writes the reason, the count and then the CRC. A
 * process killed between those stores (SIGKILL from the bench) leaves a cell whose CRC does not
 * match, which the next start takes as a power-on, as garbage in RAM after a power cycle would
 * be.
 *
 * ONE BOARD, ONE CELL. The file is locked with flock() while it is open, and a second node
 * that names it fails to start: two nodes writing one cell would make each other's cause up.
 *
 * THE LOCK BELONGS TO THE OPEN FILE DESCRIPTION, not to the descriptor (flock(2)). Without
 * flock(LOCK_UN) the lock goes only with the last reference to the description. A mapping is
 * such a reference, and the mapping of a process image that has exec'd or exited exists until
 * the last reference to the old memory map goes, which another process can hold (a read of
 * /proc/<pid>/stat or /proc/<pid>/maps takes one). The next process on the cell, started the
 * moment this one has exec'd or its exit has been seen, would then find the cell "in use". So
 * the cell is mapped through a second open file description of the file, opened for the
 * mapping and never locked, and the locked description is referred to by its descriptor only,
 * which the kernel closes at the exec (close-on-exec) and at the exit before the exit can be
 * seen. That covers a process that is killed (SIGKILL, a signal's default action, a
 * sanitizer's abort), which runs no code of its own. A reader of /proc/<pid>/fd or
 * /proc/<pid>/fdinfo holds the descriptor's description itself for a moment, so nothing is left
 * to the kernel where the process can help it: posix_retained_unlock() releases the lock at
 * once, whatever still refers to the description, and it is called at every end of a run that
 * does not close the cell: directly before the bootloader's exec, and after the reset is
 * recorded and directly before _exit() in plat_reset() (every reset reason), in the shutdown
 * guard (posix_lifecycle.c), at a power cut without a kernel (posix_flash.c) and in the test
 * payloads. posix_retained_close(), the orderly end, releases it the same way after the unmap.
 * While the lock is released nothing here writes into the cell (s_locked), until
 * posix_retained_relock() has it again.
 */
#include "posix_retained.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include "posix_file.h"
#include "retained_cell.h"

static plat_retained_cell_t *s_cell; /* the mapping, or NULL */
static int s_fd = -1;                /* open while the cell is mapped */
static bool s_locked; /* s_fd holds the lock: from the open to the close, except between
                         posix_retained_unlock() and a posix_retained_relock() that took it */
static posix_retained_info_t s_info = {.open = false,
                                       .cause = PLAT_RESET_POWER_ON,
                                       .resets = 0U,
                                       .verdict = "no cell",
                                       .handoff_verdict = "none",
                                       .have_handoff = false};

/* The pure parts of the cell (platform/common/retained_cell.c) under the names the host layer
 * and its tests have used since before the move. */
void posix_handoff_encode(const plat_boot_handoff_t *handoff,
                          uint32_t words[PLAT_RETAINED_RESERVED_WORDS])
{
    retained_handoff_encode(handoff, words);
}

const char *posix_handoff_decode(const uint32_t words[PLAT_RETAINED_RESERVED_WORDS],
                                 plat_boot_handoff_t *out)
{
    return retained_handoff_decode(words, out);
}

bool posix_retained_reason_recorded(uint32_t reason)
{
    return retained_reason_recorded(reason);
}

bool posix_reset_reason_valid(plat_reset_reason_t reason)
{
    return retained_reason_valid(reason);
}

const char *posix_reset_reason_name(plat_reset_reason_t reason)
{
    return retained_reason_name(reason);
}

uint32_t posix_retained_crc(const plat_retained_cell_t *cell)
{
    return retained_cell_crc(cell);
}

static bool fail(char *error, size_t error_len, const char *what, const char *path, int fd)
{
    const int saved = errno;

    if (fd >= 0) {
        (void)close(fd);
    }

    (void)snprintf(error, error_len, "cannot %s --retained-file %s: %s", what, path,
                   strerror(saved));
    return false;
}

/* posix_retained_open() and posix_retained_open_boot(): `keep_reason` leaves the reason of a
 * reset in the cell (the bootloader). */
static bool open_cell(const char *path, bool keep_reason, char *error, size_t error_len)
{
    struct stat info;
    bool existed;
    const char *size_verdict = NULL;
    int fd;
    int map_fd;
    void *map;

    if (s_cell != NULL) {
        (void)snprintf(error, error_len, "a retained cell is already open");
        return false;
    }

    retained_info_no_cell(&s_info);

    if (path == NULL) {
        return true;
    }

    existed = (stat(path, &info) == 0);
    fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0644);

    if (fd < 0) {
        return fail(error, error_len, "open", path, -1);
    }

    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        if (errno == EWOULDBLOCK) {
            (void)close(fd);
            (void)snprintf(error, error_len, "--retained-file %s is in use by another node", path);
            return false;
        }

        return fail(error, error_len, "lock", path, fd);
    }

    if (fstat(fd, &info) != 0) {
        return fail(error, error_len, "inspect", path, fd);
    }

    if (!S_ISREG(info.st_mode)) {
        errno = EINVAL;
        return fail(error, error_len, "use (not a regular file)", path, fd);
    }

    if (info.st_size != (off_t)sizeof(plat_retained_cell_t)) {
        /* Not a cell of this layout: give the file the cell's size; its content is garbage
         * and is replaced below. */
        size_verdict = existed ? "size" : "missing";

        if (ftruncate(fd, (off_t)sizeof(plat_retained_cell_t)) != 0) {
            return fail(error, error_len, "size", path, fd);
        }
    }

    /* The mapping through a description of its own, never locked (THE LOCK BELONGS TO THE OPEN
     * FILE DESCRIPTION): the mapping holds it, and its descriptor is not needed once mapped. */
    map_fd = posix_file_open_for_mapping(path, fd);

    if (map_fd < 0) {
        return fail(error, error_len, "map", path, fd);
    }

    map = mmap(NULL, sizeof(plat_retained_cell_t), PROT_READ | PROT_WRITE, MAP_SHARED, map_fd, 0);
    (void)close(map_fd);

    if (map == MAP_FAILED) {
        return fail(error, error_len, "map", path, fd);
    }

    s_cell = (plat_retained_cell_t *)map;
    s_fd = fd;
    s_locked = true;
    retained_cell_open(s_cell, size_verdict, keep_reason, &s_info);
    return true;
}

bool posix_retained_open(const char *path, char *error, size_t error_len)
{
    return open_cell(path, false, error, error_len);
}

bool posix_retained_open_boot(const char *path, char *error, size_t error_len)
{
    return open_cell(path, true, error, error_len);
}

bool posix_retained_set_handoff(const plat_boot_handoff_t *handoff)
{
    return (s_cell != NULL) && s_locked && retained_cell_set_handoff(s_cell, handoff);
}

void posix_retained_clear_handoff(void)
{
    if ((s_cell != NULL) && s_locked) {
        retained_cell_clear_handoff(s_cell);
    }
}

void posix_retained_unlock(void)
{
    if ((s_cell != NULL) && s_locked) {
        /* LOCK_UN removes the lock of the open file description at once, also while a copy of
         * the descriptor (or a reader of /proc/<pid>/fd or /proc/<pid>/fdinfo) still refers to
         * the description. */
        (void)flock(s_fd, LOCK_UN);
        s_locked = false;
    }
}

bool posix_retained_relock(void)
{
    if ((s_cell != NULL) && !s_locked && (flock(s_fd, LOCK_EX | LOCK_NB) == 0)) {
        s_locked = true;
    }

    return (s_cell != NULL) && s_locked;
}

bool plat_boot_handoff(plat_boot_handoff_t *out)
{
    bool present = false;

    if ((out != NULL) && s_info.have_handoff) {
        *out = s_info.handoff;
        present = true;
    }

    return present;
}

void posix_retained_note_reset(plat_reset_reason_t reason)
{
    plat_retained_cell_t *const cell = s_cell;

    if ((cell != NULL) && s_locked) {
        retained_cell_note_reset(cell, reason);
    }
}

void posix_retained_close(void)
{
    if (s_cell != NULL) {
        (void)munmap(s_cell, sizeof(plat_retained_cell_t));
        s_cell = NULL;
        /* The lock explicitly, and only then the descriptor: the close alone removes the lock
         * only when nothing else refers to the open file description, and a process forked
         * while the cell was open does until it closes its copy of the descriptor. */
        (void)flock(s_fd, LOCK_UN);
        (void)close(s_fd);
        s_fd = -1;
        s_locked = false;
    }
}

void posix_retained_get_info(posix_retained_info_t *out)
{
    *out = s_info;
}

plat_reset_reason_t plat_reset_cause(void)
{
    return s_info.cause;
}
