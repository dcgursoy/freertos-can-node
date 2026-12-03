/* SPDX-License-Identifier: MIT */
/**
 * @file
 * A line put together without the C library, for the paths that must not call it: the fatal
 * hooks and the stack report, which run with interrupts masked, perhaps in a handler, perhaps
 * after a task's stack was found broken. Text past the buffer is cut off; a line always ends
 * with a newline.
 */
#ifndef FCN_CM3_TEXT_H
#define FCN_CM3_TEXT_H

#include <stdint.h>

#define CM3_TEXT_MAX 160U

typedef struct {
    char text[CM3_TEXT_MAX];
    uint32_t length;
} cm3_text_t;

/** An empty line. */
void cm3_text_init(cm3_text_t *line);

/** Append a NUL-terminated string (NULL appends "?"). */
void cm3_text_put(cm3_text_t *line, const char *text);

/** Append a number in decimal. */
void cm3_text_put_u32(cm3_text_t *line, uint32_t value);
void cm3_text_put_i32(cm3_text_t *line, int32_t value);

/** Append the newline and write the line on UART0, polled. */
void cm3_text_write(cm3_text_t *line);

#endif /* FCN_CM3_TEXT_H */
