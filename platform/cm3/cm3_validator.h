/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The Cortex-M3 bootloader's validator for lib/boot (boot_validator_t): lib/bootimg's validation
 * of a slot (lib/image's ten checks and the image id) for the layout's target, then one more step,
 * lib/bootimg's vector-table check of the slot's payload (bootimg_entry_check_slot(), checks 1 to
 * 6 of bootimg_entry.h). A slot passes only if both accept it, so boot_select() never selects an
 * image that cannot be started from its slot: a trial linked for the other slot is REJECTED at
 * select without using an attempt, a CONFIRMED image linked for the other slot FALLs BACK, and a
 * factory image linked for the other slot is not adopted.
 *
 * It also remembers, per slot, the id its last validation returned, which the jump check compares
 * with the header it reads back (bootimg_entry.h, check c): the id that select validated.
 *
 * Steps: those of lib/bootimg, then one that reads the 192-byte table. No globals; the state is the
 * caller's cm3_validator_t. One check at a time, from the bootloader's one context.
 */
#ifndef FCN_CM3_VALIDATOR_H
#define FCN_CM3_VALIDATOR_H

#include <stdbool.h>
#include <stdint.h>

#include "boot/boot.h"
#include "bootimg/bootimg.h"
#include "bootimg/bootimg_entry.h"
#include "plat_flash.h"

/* Private to cm3_validator.c; in the header so that it can be allocated statically. */
typedef struct {
    bootimg_t image;
    boot_validator_t inner; /* lib/bootimg's validator over `image` */
    const plat_flash_layout_t *layout;
    const bootimg_entry_map_t *map;
    const flash_dev_t *dev; /* of the check that runs */
    uint32_t addr;          /* its slot */
    uint8_t phase;
    boot_check_t result;
    boot_image_info_t info; /* lib/bootimg's, until the table is checked */
    bootimg_entry_status_t entry_status;
    bool valid[PLAT_FLASH_SLOTS];
    uint8_t id[PLAT_FLASH_SLOTS][BOOT_IMAGE_ID_SIZE];
} cm3_validator_t;

/** Prepare `v` for the slots of `layout`, images for layout->image_target, tables as `map` says,
 *  and fill `out`. False, writing nothing, for a NULL argument. */
bool cm3_validator_init(cm3_validator_t *v, const plat_flash_layout_t *layout,
                        const bootimg_entry_map_t *map, boot_validator_t *out);

/** The id the last validation of the slot at device address `addr` returned, if it accepted the
 *  slot: true with `id` filled; false if it refused it, never checked it, or `addr` is no slot. */
bool cm3_validator_id(const cm3_validator_t *v, uint32_t addr, uint8_t id[BOOT_IMAGE_ID_SIZE]);

/**
 * The jump check (bootimg_entry.h, a to e) of the slot `sel` selected, on `dev`: the header read
 * back against the selection's version, the layout's target and the id this validator returned
 * for the slot (cm3_validator_id()), the vector table again, and `refused_writes`, the write
 * guard's count of programs and erases it refused (check e: anything but 0 fails). The
 * bootloader's step 7, here so that tests/cm3/test_cm3_jump_checks.c runs the same code on the
 * same device. BOOTIMG_ENTRY_E_ID if the validator never accepted the slot; BOOTIMG_ENTRY_E_ARG
 * for a NULL pointer. Fills `out` as bootimg_entry_check_jump() does.
 */
bootimg_entry_status_t cm3_validator_check_jump(const cm3_validator_t *v,
                                                const boot_selection_t *sel, const flash_dev_t *dev,
                                                uint32_t refused_writes, bootimg_entry_t *out);

/** The vector-table check's result of the last check (BOOTIMG_ENTRY_OK if it did not get there). */
bootimg_entry_status_t cm3_validator_entry_status(const cm3_validator_t *v);

/**
 * Why slot `slot` of `layout` in `dev` is or is not bootable, for the line about "nothing
 * bootable": lib/image's verdict ("ok", "bad_magic", "bad_target", ...), or for an image lib/image
 * accepts, "vector table: <bootimg_entry_status_name()>" if its table fails. Reads the whole slot.
 */
const char *cm3_validator_slot_verdict(const flash_dev_t *dev, const plat_flash_layout_t *layout,
                                       const bootimg_entry_map_t *map, uint8_t slot);

#endif /* FCN_CM3_VALIDATOR_H */
