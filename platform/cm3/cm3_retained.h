/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The retained cell of the Cortex-M3 (plat_retained.h): a plat_retained_cell_t at 0x2001FF00, in
 * the NOLOAD section .retained that ld/memory.ld places there for every program, so that the
 * bootloader and the image of either slot find it at the same address. The rules are those of
 * platform/common/retained_cell.h; this file only provides the memory.
 *
 * ON THE AN385 the cell is the only source of the reset cause: the board has no reset-cause
 * register. A software reset (plat_reset(): a request, an assert, a stack overflow) writes its
 * reason, then sets SYSRESETREQ; a fault writes PLAT_RESET_IMAGE_FAULT; the watchdog's first
 * expiry raises NMI, whose handler writes PLAT_RESET_WATCHDOG and seals the cell before it does
 * anything else (cm3_reset.c). A reset that writes nothing (the watchdog's second expiry, when the
 * NMI handler failed before its write) leaves the reason the image's start wrote,
 * PLAT_RESET_POWER_ON. QEMU keeps the RAM across SYSRESETREQ and the watchdog's reset and starts
 * a new process with it zeroed, which fails the magic: a power-on.
 */
#ifndef FCN_CM3_RETAINED_H
#define FCN_CM3_RETAINED_H

#include <stdbool.h>

#include "plat_retained.h"
#include "platform.h"
#include "retained_cell.h"

/** The cell. Any context may note a reset into it (cm3_retained_note_reset()); the rest is for
 *  the start. */
extern plat_retained_cell_t cm3_retained_cell;

/**
 * Open the cell for this run (retained_cell_open()): the bootloader with `keep_reason` true,
 * which leaves the reason for the image, the image with false. Once per run, after .bss is set
 * up and before anything could record a reset.
 */
void cm3_retained_open(bool keep_reason);

/** What the open found. */
const retained_info_t *cm3_retained_info(void);

/** Write the hand-off into the cell and seal it (retained_cell_set_handoff()). */
bool cm3_retained_set_handoff(const plat_boot_handoff_t *handoff);

/** Record a reset (retained_cell_note_reset()): plain stores, any context, before .data and .bss
 *  are set up as well. */
void cm3_retained_note_reset(plat_reset_reason_t reason);

#endif /* FCN_CM3_RETAINED_H */
