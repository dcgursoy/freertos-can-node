/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The CMSDK watchdog of the AN385 behind plat_wdg.h. It counts down from LOAD at 25 MHz; its
 * first expiry raises NMI (whose handler records PLAT_RESET_WATCHDOG, cm3_reset.h), its second,
 * with the interrupt still set, resets the system (RESEN). LOAD = timeout in ms x 25,000. A kick
 * is three stores under a saved PRIMASK: unlock (0x1ACCE551), INTCLR (which also reloads the
 * count), lock. The range of plat_wdg_start() stays the interface's, 1 to 26,214 ms.
 *
 * The bootloader arms it for the image's start (cm3_jump.c, with CM3_WDG_JUMP_LOAD): an image
 * that hangs before its own plat_wdg_start() is reset as well, and its attempt is used. The
 * image's first plat_wdg_start() (its record of a start is cleared with its .bss) takes that
 * arming over with the image's timeout; a later start in the same run returns false and changes
 * nothing, as plat_wdg.h says (tests/cm3/test_cm3_wdg.c).
 */
#ifndef FCN_CM3_WDG_H
#define FCN_CM3_WDG_H

#include <stdint.h>

#include "plat_wdg.h"

/** Counts of the watchdog's clock per millisecond. */
#define CM3_WDG_COUNTS_PER_MS 25000U

/** The timeout the bootloader arms for the image's start: 2 s. */
#define CM3_WDG_JUMP_MS   2000U
#define CM3_WDG_JUMP_LOAD (CM3_WDG_JUMP_MS * CM3_WDG_COUNTS_PER_MS)

/** Arm the watchdog with `load` counts, interrupt and reset enabled. No PRIMASK handling: for a
 *  caller that has masked interrupts already (the jump), or that runs alone. */
void cm3_wdg_arm(uint32_t load);

#endif /* FCN_CM3_WDG_H */
