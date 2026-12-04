/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The flash of the Cortex-M3 build (plat_flash.h): lib/flash's NOR model (nor.c, used in place)
 * over the AN385's 16 MiB PSRAM at 0x21000000, which the harness backs with a file. The AN385 has
 * no flash part; the model makes the PSRAM follow every rule of flash.h (write once per unit,
 * erase by sector) and is the same model the host uses, so the update code meets the same
 * device. The layout is the host's (platform/common/flash_table.h), with images for
 * IMAGE_TARGET_MPS2_AN385, so that the host's flash tool and decoders serve the target's file.
 *
 * THE MODELLED TIMES (a program 0.4 ms, a sector erase 45 ms, as on the host) are waited after
 * each operation by the wait function the program gives: the bootloader's is a busy wait on timer
 * 0 (cm3_time_wait_ns()), the node's a task delay (node_main_cm3.c). Reads do not wait.
 *
 * THE WRITE GUARD (cm3_flash_guard_t) is a device in front of another that passes reads and
 * passes programs and erases only inside one area: the bootloader's guard allows the metadata
 * only. A program or an erase that reaches outside the area changes nothing, answers
 * FLASH_E_RANGE and is counted. Between the validation of a slot and the jump to it, the
 * bootloader writes the flash only through its guard, so a guard that has refused nothing proves
 * the slots unchanged since they were validated (bootimg_entry.h, check e), which is why the
 * payload's digest is not computed again before the jump.
 *
 * Every function is for one task at a time, never an interrupt handler (flash.h).
 */
#ifndef FCN_CM3_FLASH_H
#define FCN_CM3_FLASH_H

#include <stdbool.h>
#include <stdint.h>

#include "bootimg/bootimg_entry.h"
#include "flash/flash.h"
#include "plat_flash.h"

/** The CPU address of device address 0: the PSRAM. */
#define CM3_FLASH_CPU_BASE 0x21000000U

/** Waits `ns` nanoseconds, the modelled time of the operation just done. */
typedef void (*cm3_flash_wait_fn)(uint32_t ns);

/** A write guard (see THE WRITE GUARD). Caller memory; read it through the functions below. */
typedef struct {
    const flash_dev_t *inner;
    plat_flash_area_t allowed;
    uint32_t refused; /* programs and erases refused */
    flash_dev_t dev;  /* the guarded device */
} cm3_flash_guard_t;

/** Set up the device over the PSRAM, with `wait` (not NULL) for the modelled times. The PSRAM is
 *  used as it is: what the file holds is the flash's content. Returns false for a NULL `wait`.
 *  Once per run, before plat_flash_device(). */
bool cm3_flash_open(cm3_flash_wait_fn wait);

/** Where everything lies in the CPU's address space, for lib/bootimg's entry checks. */
const bootimg_entry_map_t *cm3_flash_entry_map(void);

/**
 * Put `guard` in front of `inner`, allowing programs and erases in `allowed` only, and return the
 * guarded device (geometry and reads are those of `inner`). NULL for a NULL argument or an area
 * outside the device.
 */
const flash_dev_t *cm3_flash_guard_init(cm3_flash_guard_t *guard, const flash_dev_t *inner,
                                        plat_flash_area_t allowed);

/** Programs and erases the guard has refused since its init; 0 for a NULL `guard`. */
uint32_t cm3_flash_guard_refused(const cm3_flash_guard_t *guard);

#endif /* FCN_CM3_FLASH_H */
