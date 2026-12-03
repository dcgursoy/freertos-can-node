/* SPDX-License-Identifier: MIT */
/**
 * @file
 * What every bootloader of the project shares, whatever it runs on: lib/boot's configuration
 * from a platform's flash layout, the hand-off (plat_retained.h, THE HAND-OFF) from what
 * boot_select() decided, the text of an image version and of a slot, and the lines of the boot
 * log about the metadata, the selection and why nothing is bootable. The host's bootloader
 * (platform/posix/boot_main.c) and flash tool (flash_tool.c) use them, through boot_host.h; the
 * Cortex-M3's bootloader (platform/cm3/boot_main_cm3.c) uses them as they are, so that both
 * write the same log.
 *
 * Pure C11: no host header and no allocation. The log lines go through lib/log, tagged "boot",
 * into whatever sink the program installed. Built by both platforms and unit-tested on the host
 * and on the Cortex-M3 in QEMU (tests/unit/test_boot_common.c).
 */
#ifndef FCN_BOOT_COMMON_H
#define FCN_BOOT_COMMON_H

#include <stdint.h>

#include "boot/boot.h"
#include "plat_flash.h"
#include "plat_retained.h"

/** Room for the text of an image version: "255.255.65535" and the terminating zero. */
#define BOOT_COMMON_VERSION_TEXT 14U

/**
 * lib/boot's configuration for the flash `layout`: the device `dev` (NULL if the run has no
 * flash, which boot_init() refuses), the metadata area and the two slots of `layout`, and
 * `validator` (NULL: none, for a caller that only describes or confirms). Fills `out`
 * completely. The validator checks images for layout->image_target, which the caller gives it.
 */
void boot_common_config(boot_config_t *out, const plat_flash_layout_t *layout,
                        const flash_dev_t *dev, const boot_validator_t *validator);

/** The hand-off (plat_retained.h, THE HAND-OFF) that tells the image what `sel`, the result of
 *  a boot_select() that returned BOOT_OK, decided. */
void boot_common_handoff(const boot_selection_t *sel, plat_boot_handoff_t *out);

/** "major.minor.patch" of an image version (lib/image's encoding) into `text` (at least
 *  BOOT_COMMON_VERSION_TEXT bytes); returns `text`. */
const char *boot_common_version_text(uint32_t version, char *text);

/** The name of a slot index: "A", "B", or "none". */
const char *boot_common_slot_name(uint8_t slot);

/**
 * lib/image's verdict on `slot` of `layout` in `dev`, from a validation of its own for images
 * of layout->image_target ("ok", "bad_magic", "bad_target", ...): why a slot is not bootable,
 * for the line about "nothing bootable". Reads the whole slot.
 */
const char *boot_common_slot_verdict(const flash_dev_t *dev, const plat_flash_layout_t *layout,
                                     uint8_t slot);

/** Log the metadata as boot_describe() finds them in `b`: one line, "metadata: ...", a warning
 *  if they cannot be read. */
void boot_common_log_metadata(boot_t *b);

/** Log what `sel` (boot_select()'s result) decided: the state change it made, a write of it that
 *  failed, and the slot it starts, one line each, "select: ...". */
void boot_common_log_selection(const boot_selection_t *sel);

#endif /* FCN_BOOT_COMMON_H */
