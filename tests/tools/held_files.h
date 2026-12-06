/* SPDX-License-Identifier: MIT */
/*
 * The descriptors a holder of tests/tools keeps (exit_held.c, boot_held.c). A holder shares the
 * ended program's memory map and has a copy of its descriptor table. It keeps the copies of the
 * descriptors of regular files, the flash file and the retained cell among them, as a process
 * that reads /proc/<pid>/fd or /proc/<pid>/fdinfo of the program at the moment of its end holds
 * the file of a descriptor for a moment (docs/bug-log.md, 010 and 012): the open file
 * descriptions that the program locked then outlive its end, and a lock it did not release
 * itself with flock(LOCK_UN) is still held. Every other descriptor it closes, pipes and sockets
 * among them, so that nobody who waits for their end waits for the holder.
 */
#ifndef FCN_TEST_HELD_FILES_H
#define FCN_TEST_HELD_FILES_H

/* The descriptors looked at one by one; a holder closes every one above them unseen. More than
 * the programs under test ever have open. */
#define HELD_DESCRIPTORS 1024

/* Which descriptors a holder keeps. */
typedef struct {
    unsigned char keep[HELD_DESCRIPTORS]; /* not 0: keep this descriptor */
} held_files_t;

/* The program, before it starts the holder: marks its descriptors of regular files, and `also`
 * (the holder's own end of a pipe or FIFO). */
void held_files_choose(held_files_t *files, int also);

/* The holder: closes every descriptor of its table that is not marked. Raw system calls only,
 * and not instrumented by AddressSanitizer or UndefinedBehaviorSanitizer: the holder runs with
 * another thread's per-thread state. (A ThreadSanitizer build has no holders at all.) */
void held_files_close_others(const held_files_t *files);

#endif /* FCN_TEST_HELD_FILES_H */
