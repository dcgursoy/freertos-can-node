/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The time base of platform/cm3: CMSDK timer 0, a 32-bit down-counter at 25 MHz that runs freely
 * from 0xFFFFFFFF and wraps every 171.8 s, extended to 64 bits by counting its wraps
 * (platform/common/time_extend.h: a lock-free double read of the wrap count around the counter,
 * with the pending-wrap flag). One count is 40 ns. plat_time_ns() and plat_run_time_counter_us()
 * (platform.h) come from it.
 *
 * Two ways to count the wraps. POLLED (the bootloader, which runs with no interrupt enabled):
 * each read counts a wrap that is pending, so a read at least every 171 s keeps the count; the
 * bootloader reads it for every log line and every modelled flash wait. INTERRUPT (the node,
 * M5): timer 0's interrupt (IRQ 8) at a priority above configMAX_SYSCALL_INTERRUPT_PRIORITY
 * counts them in cm3_time_wrap_handler(), and reads only count.
 *
 * QEMU's timer follows the host's clock: no time read here is a figure of the target.
 */
#ifndef FCN_CM3_TIME_H
#define FCN_CM3_TIME_H

#include <stdbool.h>
#include <stdint.h>

/** Nanoseconds per count at 25 MHz. */
#define CM3_TIME_NS_PER_COUNT 40U

/** Start timer 0 from 0, counting its wraps by polling (`polled` true) or by its interrupt. Any
 *  earlier count is lost. The interrupt's NVIC line is the caller's to enable. */
void cm3_time_start(bool polled);

/** Counts of 40 ns since cm3_time_start(). Any context. */
uint64_t cm3_time_counts(void);

/** Wait at least `ns` nanoseconds, busy (the bootloader's modelled flash times). */
void cm3_time_wait_ns(uint32_t ns);

/** Count one wrap and clear its flag: the body of timer 0's interrupt handler (IRQ 8). */
void cm3_time_wrap_handler(void);

#endif /* FCN_CM3_TIME_H */
