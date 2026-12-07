/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The entry checks of an image that runs in place on a Cortex-M: whether the vector table at
 * the start of its payload can be started at all, and, directly before the bootloader's jump,
 * whether the slot still holds the image that boot_select() validated. Pure: the device is read
 * through flash_dev_t, and where it lies in the CPU's address space and where the RAM is are
 * parameters (bootimg_entry_map_t), so the host tests every refusal under its sanitizers and
 * coverage, and the Cortex-M3 runs the same code in QEMU.
 *
 * THE VECTOR TABLE of an image is the first BOOTIMG_ENTRY_TABLE_WORDS words of its payload, at
 * slot offset IMAGE_PAYLOAD_OFFSET (lib/image), little-endian: word 0 the initial main stack
 * pointer, word 1 the reset handler, words 2 and 3 the NMI and HardFault handlers, the rest the
 * other exceptions and the 32 interrupts of QEMU's AN385 NVIC. Its address is the CPU address
 * of the payload: map->cpu_base + slot address + 256. The checks (bootimg_entry_check_table()),
 * in this order, the first that fails giving the result:
 *
 *    1. the table address is aligned to 256 bytes, the table's size (192) rounded up to a
 *       power of two, which ARMv7-M requires of VTOR (QEMU masks VTOR only to 128 bytes, so
 *       nothing else would notice)                                  BOOTIMG_ENTRY_E_TABLE_ALIGN
 *    2. the payload holds the whole table and one byte of code      BOOTIMG_ENTRY_E_PAYLOAD_SIZE
 *    3. word 0 is 8-aligned and in (map->ram_start, map->stack_limit]: a main stack in the RAM
 *       and below the retained cell                                 BOOTIMG_ENTRY_E_STACK
 *    4. word 1 is odd (Thumb) and (word 1 & ~1) lies in the payload's code, after the table:
 *       [table + 192, table + payload_size)                         BOOTIMG_ENTRY_E_RESET
 *    5. words 2 and 3 are not 0: an NMI (the watchdog's first expiry) and a HardFault must
 *       have a handler                                              BOOTIMG_ENTRY_E_HANDLER
 *    6. every word 2..47 is 0 (no handler: reserved, or an interrupt the image never enables)
 *       or odd with (word & ~1) in the payload's code as in 4       BOOTIMG_ENTRY_E_VECTOR
 *
 * An image linked for the other slot fails 4 (its reset handler lies 1 MiB away), one whose
 * Thumb bit was cleared fails 4, one whose stack is the cell fails 3.
 *
 * THE JUMP CHECK (bootimg_entry_check_jump()), the last thing before the jump, after the
 * selection and before the hand-off, in this order:
 *
 *    a. the 256 header bytes are read from the device again and decode (lib/image's checks 3
 *       to 7)                                         BOOTIMG_ENTRY_E_FLASH, BOOTIMG_ENTRY_E_HEADER
 *    b. target == the expected one, 1 <= payload_size <= slot size - 256, and image_version ==
 *       the version boot_select() reported        BOOTIMG_ENTRY_E_TARGET, BOOTIMG_ENTRY_E_SIZE,
 *                                                 BOOTIMG_ENTRY_E_VERSION
 *    c. the image id (lib/bootimg, THE IMAGE ID) of the header read in a equals the id the
 *       validation returned when the slot was selected                    BOOTIMG_ENTRY_E_ID
 *    d. the vector table, read again, passes the checks above (their results)
 *    e. the flash has not been written outside its metadata since the validation: the caller's
 *       statement, from the write guard in front of the device         BOOTIMG_ENTRY_E_WRITTEN
 *
 * The payload's digest is not computed again: the guard (e) is what keeps the payload as it was
 * validated, since only a program or an erase of the device could change it, and the header's
 * id (c) ties the slot to the validated image. On success `out` holds the table address, the
 * stack pointer and the reset handler to jump to.
 *
 * CONTEXT. No state; each call works on what it is given. A check reads at most one header and
 * one table (448 bytes) through the device and needs about 600 bytes of stack (the header, the
 * table, the SHA-256 of the id). Any task; not from an interrupt handler, since a device read
 * may wait.
 */
#ifndef FCN_BOOTIMG_ENTRY_H
#define FCN_BOOTIMG_ENTRY_H

#include <stdbool.h>
#include <stdint.h>

#include "boot/boot.h"
#include "flash/flash.h"

/** Words of the vector table: 16 exceptions and the 32 interrupts of QEMU's AN385 NVIC. */
#define BOOTIMG_ENTRY_TABLE_WORDS 48U

/** Bytes of the vector table. */
#define BOOTIMG_ENTRY_TABLE_SIZE (BOOTIMG_ENTRY_TABLE_WORDS * 4U)

/** The alignment VTOR needs for that table: its size rounded up to a power of two. */
#define BOOTIMG_ENTRY_TABLE_ALIGN 256U

/** The result of a check: OK, or the first check that failed (see the lists above). */
typedef enum {
    BOOTIMG_ENTRY_OK = 0,
    BOOTIMG_ENTRY_E_ARG,          /**< a bad argument: see each function's list */
    BOOTIMG_ENTRY_E_FLASH,        /**< a read of the device failed */
    BOOTIMG_ENTRY_E_TABLE_ALIGN,  /**< 1: the table is not 256-aligned */
    BOOTIMG_ENTRY_E_PAYLOAD_SIZE, /**< 2: the payload is not larger than the table */
    BOOTIMG_ENTRY_E_STACK,        /**< 3: word 0 */
    BOOTIMG_ENTRY_E_RESET,        /**< 4: word 1 */
    BOOTIMG_ENTRY_E_HANDLER,      /**< 5: word 2 or 3 is 0 */
    BOOTIMG_ENTRY_E_VECTOR,       /**< 6: a word 2..47 */
    BOOTIMG_ENTRY_E_HEADER,       /**< a: the header does not decode */
    BOOTIMG_ENTRY_E_TARGET,       /**< b: another target */
    BOOTIMG_ENTRY_E_SIZE,         /**< b: a payload size outside 1..slot size - 256 */
    BOOTIMG_ENTRY_E_VERSION,      /**< b: not the version that was selected */
    BOOTIMG_ENTRY_E_ID,           /**< c: not the image that was validated */
    BOOTIMG_ENTRY_E_WRITTEN       /**< e: the flash was written outside its metadata */
} bootimg_entry_status_t;

/** Where things lie in the CPU's address space. */
typedef struct {
    uint32_t cpu_base;    /**< the CPU address of device address 0 (the AN385: 0x21000000) */
    uint32_t ram_start;   /**< the first byte of the RAM; a stack pointer must lie above it */
    uint32_t stack_limit; /**< the highest initial stack pointer: the end of the RAM a stack may
                               use (the AN385: 0x2001FF00, where the retained cell begins) */
} bootimg_entry_map_t;

/** What a check found, for the jump and its log line. */
typedef struct {
    uint32_t table;        /**< the CPU address of the vector table */
    uint32_t stack;        /**< its word 0, the initial main stack pointer */
    uint32_t reset;        /**< its word 1, the reset handler with its Thumb bit */
    uint32_t payload_size; /**< from the header */
} bootimg_entry_t;

/** What the jump check is given. */
typedef struct {
    const flash_dev_t *dev;
    uint32_t slot_addr;          /**< the selected slot (boot_selection_t.addr) */
    uint32_t slot_size;          /**< and its size */
    uint32_t target;             /**< the image target the bootloader starts */
    uint32_t version;            /**< boot_selection_t.version */
    const uint8_t *validated_id; /**< BOOT_IMAGE_ID_SIZE bytes: the id the validation returned
                                       for this slot when it was selected */
    bool written_outside_meta;   /**< the write guard refused or saw a write outside the
                                       metadata since the validation (check e) */
} bootimg_entry_jump_t;

/**
 * Checks 1 to 6 on the table `words` (BOOTIMG_ENTRY_TABLE_WORDS words, as the CPU reads them)
 * of a payload of `payload_size` bytes at CPU address `table`. Fills `out` (when not NULL)
 * with what the table says, whatever the result. BOOTIMG_ENTRY_E_ARG for a NULL `words` or
 * `map`. Any context.
 */
bootimg_entry_status_t bootimg_entry_check_table(const uint32_t words[BOOTIMG_ENTRY_TABLE_WORDS],
                                                 uint32_t table, uint32_t payload_size,
                                                 const bootimg_entry_map_t *map,
                                                 bootimg_entry_t *out);

/**
 * Read the vector table of the image in the slot at device address `slot_addr` of `dev` and
 * run checks 1 to 6 on it, for a payload of `payload_size` bytes (from the header the caller
 * validated). BOOTIMG_ENTRY_E_ARG for a NULL pointer (a device without a read function too), a
 * slot whose table does not lie inside the device, or a map whose cpu_base makes the table's
 * address (map->cpu_base + slot_addr + 256) wrap past 2^32; BOOTIMG_ENTRY_E_FLASH if the read
 * fails. A table that starts below 2^32 is left to the checks (1 refuses one that is not
 * 256-aligned). Reads BOOTIMG_ENTRY_TABLE_SIZE bytes.
 */
bootimg_entry_status_t bootimg_entry_check_slot(const flash_dev_t *dev, uint32_t slot_addr,
                                                uint32_t payload_size,
                                                const bootimg_entry_map_t *map,
                                                bootimg_entry_t *out);

/**
 * The jump check, a to e above, on `in`. Fills `out` (when not NULL) on BOOTIMG_ENTRY_OK, and
 * with what was found so far otherwise. BOOTIMG_ENTRY_E_ARG for a NULL pointer (a device
 * without a read function too), or a slot that does not lie inside the device or cannot hold a
 * header and a table; check d also gives bootimg_entry_check_slot()'s BOOTIMG_ENTRY_E_ARG.
 */
bootimg_entry_status_t bootimg_entry_check_jump(const bootimg_entry_jump_t *in,
                                                const bootimg_entry_map_t *map,
                                                bootimg_entry_t *out);

/** A name for `status`, for logs: "ok", "bad_argument", "flash_error", "table_align",
 *  "payload_size", "stack", "reset", "handler", "vector", "header", "target", "size",
 *  "version", "id", "written"; "unknown" otherwise. Any context. */
const char *bootimg_entry_status_name(bootimg_entry_status_t status);

#endif /* FCN_BOOTIMG_ENTRY_H */
