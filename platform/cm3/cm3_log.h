/* SPDX-License-Identifier: MIT */
/**
 * @file
 * lib/log's sink on the Cortex-M3: the console, UART0. Two ways to write a line.
 *
 * POLLED: byte by byte before log_write() returns, waiting for room before each. Right wherever
 * nothing else may run: the bootloader throughout, the node before its scheduler starts, and
 * every fatal path (cm3_log_panic()). With QEMU's UART each byte leaves at once.
 *
 * THE RING (the node, once its scheduler runs; cm3_log_start_ring()): a line is copied into a
 * 4 KiB byte ring inside a critical section, in handler mode its FROM_ISR form, and UART0's
 * transmit interrupt (IRQ 1, priority CM3_PRIO_UART, below every other interrupt of the node)
 * drains it. A writer never waits for the UART: a line that does not fit into the ring whole is
 * dropped, never cut, and counted (cm3_log_stats()). Before the scheduler runs, the sink writes
 * polled even after cm3_log_start_ring(): the port keeps interrupts masked from the first
 * critical section until the scheduler starts, so the drain could not run.
 *
 * Lines from different contexts never interleave: a line enters the ring in one critical section,
 * and the drain sends bytes in ring order.
 *
 * The polled sink is cm3_log.c (the board library, which the bootloader links); the ring,
 * cm3_log_panic() and cm3_log_stats() are cm3_log_ring.c (the node's library: it needs the
 * kernel).
 */
#ifndef FCN_CM3_LOG_H
#define FCN_CM3_LOG_H

#include <stddef.h>
#include <stdint.h>

#include "log/log.h"

/** Bytes the ring holds. */
#define CM3_LOG_RING_BYTES 4096U

/** What the ring has done since cm3_log_start_ring(). */
typedef struct {
    uint32_t lines;         /**< lines that went into the ring */
    uint32_t dropped;       /**< lines dropped because the ring had no room for them */
    uint32_t dropped_bytes; /**< their bytes */
    uint32_t peak_bytes;    /**< the most the ring held at once */
} cm3_log_stats_t;

/** Start UART0 and lib/log with the polled sink and plat_time_ns() as its clock, at `level`. */
void cm3_log_start_polled(log_level_t level);

/** Start UART0 and lib/log with the ring sink (see THE RING), at `level`. Call once, before the
 *  scheduler starts, from main(); UART0's transmit interrupt is enabled here. */
void cm3_log_start_ring(log_level_t level);

/** The polled sink: `len` bytes of `line` to UART0, waiting for room. Any context. */
void cm3_log_polled_sink(const char *line, size_t len);

/**
 * A fatal path: with interrupts masked (the caller's), send what the ring still holds, polled,
 * and write every later line polled. Call it before the fatal path's own lines, so that they
 * come after what was logged before them. Any context, once main() has run (it reads .bss).
 * The exception paths and _sbrk() call it through cm3_fatal_flush() (cm3_reset.h), which first
 * checks that the ring was set up in this start.
 */
void cm3_log_panic(void);

/** The ring's counts (zero before cm3_log_start_ring()). Any context. */
void cm3_log_stats(cm3_log_stats_t *out);

/** UART0's transmit interrupt (IRQ 1): the drain. */
void UART0_TX_Handler(void);

#endif /* FCN_CM3_LOG_H */
