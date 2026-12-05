/* SPDX-License-Identifier: MIT */
/**
 * @file
 * A keeper: a process that keeps another process's references to its files alive after that
 * process has let go of them or has ended. For the tests of a lock that must be free although
 * something still refers to the locked file's open file description.
 *
 * A flock lock belongs to the open file description, and goes with flock(LOCK_UN) or with the
 * last reference to the description. Another process can hold such a reference for a moment
 * after a process has ended: a reader of its /proc/<pid>/fd or /proc/<pid>/fdinfo holds the
 * file of a descriptor, and a reader of its /proc/<pid>/maps or /proc/<pid>/stat holds its
 * memory map and with it the descriptions its mappings refer to (docs/bug-log.md, 010 and 012).
 * A keeper is that state without chance, for as long as the test wants. It is forked by the
 * process once the files are open and mapped, so it has the mappings too, and it waits until
 * the test lets it go. It keeps one of two sets of references:
 *   - map_keeper_fork(): its copies of the descriptors of regular files (the locked ones among
 *     them) and the mappings, as a reader of fd or fdinfo does. A lock that the process did not
 *     release itself with flock(LOCK_UN) is still held while the keeper lives, whatever the
 *     process closed. For the tests of those releases.
 *   - map_keeper_fork_mappings(): the mappings only, as a reader of maps or stat does. The
 *     process maps each file through a description that is never locked (posix_retained.c, THE
 *     LOCK BELONGS TO THE OPEN FILE DESCRIPTION), so a lock goes with the process's last
 *     descriptor of the locked description even without a release. For the test of a process
 *     that is killed, which releases nothing.
 * Every other descriptor the keeper closes (pipes among them, so that nobody waits for their
 * end because of it), but its two pipe ends.
 *
 * The test calls map_keeper_prepare() before it starts the processes whose references are to be
 * kept (they inherit the pipes), each of those forks a keeper once its files are mapped, and the
 * test calls map_keeper_end() when it has looked at the files. A test that ends without that
 * call ends its keepers too: the pipe they wait on closes with it.
 */
#ifndef FCN_TEST_MAP_KEEPER_H
#define FCN_TEST_MAP_KEEPER_H

#include <stdbool.h>
#include <sys/types.h>

/** The pipes of a test's keepers. */
typedef struct {
    int let_go[2]; /**< the keepers wait for the end of this pipe */
    int gone[2];   /**< at its end once every keeper has ended */
} map_keeper_t;

/** Make the pipes. Returns false if the kernel gave none. The test, before it forks. */
bool map_keeper_prepare(map_keeper_t *keeper);

/**
 * Fork a keeper of the calling process's descriptors of regular files and of its mappings, as
 * they are now. Returns the keeper's process id once the keeper has closed every other
 * descriptor but its pipe ends; -1 if the fork failed. The keeper never returns from this call.
 * Call it with one thread only, as any fork.
 */
pid_t map_keeper_fork(const map_keeper_t *keeper);

/**
 * As map_keeper_fork(), but the keeper closes every descriptor but its pipe ends, so that it
 * refers to the files through the mappings only once this call has returned.
 */
pid_t map_keeper_fork_mappings(const map_keeper_t *keeper);

/** Let every keeper go and wait until all of them have ended. Returns false if that could not
 *  be seen. The test, once: the pipes are closed. */
bool map_keeper_end(const map_keeper_t *keeper);

#endif /* FCN_TEST_MAP_KEEPER_H */
