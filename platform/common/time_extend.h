/* SPDX-License-Identifier: MIT */
/**
 * @file
 * A 32-bit hardware counter extended to 64 bits: the arithmetic of the Cortex-M3's time base
 * (platform/cm3/cm3_time.c), which counts timer 0's wraps in software. Pure C11, so that the
 * host tests it (tests/unit/test_time_extend.c) and both platforms build it.
 *
 * THE READ. A reader takes the wrap count, then the counter (as counts elapsed since the last
 * wrap: for a down-counter from 0xFFFFFFFF, 0xFFFFFFFF - VALUE), then whether a wrap is pending
 * (the timer's interrupt flag, set by the hardware at the wrap and cleared by the code that
 * counts the wrap), then the wrap count again, and reads again if the two counts differ. A wrap
 * the counting code has not yet counted is pending, and the reader cannot tell whether its
 * counter value was read before or after that wrap: a small value was read after it (the wrap
 * belongs to the count), a large one before it (it does not). time_extend() decides by the
 * half period, which holds as long as no reader takes longer than half a period (86 s at 25 MHz)
 * between its counter read and its flag read, and no wrap stays uncounted for longer.
 */
#ifndef FCN_TIME_EXTEND_H
#define FCN_TIME_EXTEND_H

#include <stdbool.h>
#include <stdint.h>

/** The counts elapsed since the last wrap below which a pending wrap is taken as having happened
 *  before the counter was read: half the counter's period. */
#define TIME_EXTEND_HALF 0x80000000U

/**
 * The 64-bit count of a read: `wraps` counted wraps, `elapsed` counts since the last of them,
 * and `wrap_pending`, a wrap that happened but is not in `wraps` (see THE READ). Any context.
 */
uint64_t time_extend(uint32_t wraps, uint32_t elapsed, bool wrap_pending);

#endif /* FCN_TIME_EXTEND_H */
