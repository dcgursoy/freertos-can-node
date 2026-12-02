/* SPDX-License-Identifier: MIT */
/**
 * @file
 * lib/log's sink on the Cortex-M3: the console, UART0. This milestone has the polled sink only,
 * which the bootloader uses throughout and which is right wherever nothing else may run: before
 * the scheduler and on the fatal paths. Each line is written byte by byte before log_write()
 * returns; with QEMU's UART that is at once. (The node's ring, drained by UART0's transmit
 * interrupt, is M5's.)
 */
#ifndef FCN_CM3_LOG_H
#define FCN_CM3_LOG_H

#include <stddef.h>

#include "log/log.h"

/** Start UART0 and lib/log with the polled sink and plat_time_ns() as its clock, at `level`. */
void cm3_log_start_polled(log_level_t level);

/** The polled sink: `len` bytes of `line` to UART0, waiting for room. Any context. */
void cm3_log_polled_sink(const char *line, size_t len);

#endif /* FCN_CM3_LOG_H */
