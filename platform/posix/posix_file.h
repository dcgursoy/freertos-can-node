/* SPDX-License-Identifier: MIT */
/**
 * @file
 * What the host's two locked files, the retained cell (posix_retained.c) and the flash file
 * (posix_flash.c), share: the open file description each is mapped through.
 */
#ifndef FCN_POSIX_FILE_H
#define FCN_POSIX_FILE_H

/**
 * Open the file of the locked descriptor `locked_fd` a second time, at `path`, for its mapping:
 * a new open file description, never locked, close-on-exec. A flock lock belongs to the open
 * file description, and a mapping refers to the description it was made through for as long
 * as the memory map that holds it exists, which another process can keep alive past the end of
 * this one (posix_retained.c, THE LOCK BELONGS TO THE OPEN FILE DESCRIPTION). Mapped through
 * this description, the file's lock goes with the locked description's own descriptors.
 * Returns the descriptor, which the caller closes once the file is mapped; -1 with errno set if
 * the file cannot be opened, or with ESTALE if `path` names another file than `locked_fd` by
 * now (renamed or replaced since the locked open).
 */
int posix_file_open_for_mapping(const char *path, int locked_fd);

#endif /* FCN_POSIX_FILE_H */
