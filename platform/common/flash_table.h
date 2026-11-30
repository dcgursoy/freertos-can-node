/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The numbers of the flash layout (plat_flash.h, THE LAYOUT), and the checks that tie them
 * together. The host's flash (platform/posix/posix_flash.c) is built from them, and the
 * Cortex-M3 build's flash has the same geometry and areas, so that the host's flash tool and the
 * decoders (tools/fcn_tools/flash.py) serve its flash file as well: only the target of the images
 * in the slots and where the device lies in the CPU's address space differ.
 *
 *     area      offset      size        sectors
 *     meta      0x000000    0x002000    0 - 1       two sectors, used in turn by lib/boot
 *     slot A    0x002000    0x100000    2 - 257     1 MiB
 *     slot B    0x102000    0x100000    258 - 513   1 MiB
 *
 * The geometry is that of a 3 V serial NOR (Winbond W25Q128JV: 4 KiB sectors, 256-byte pages)
 * with 8-byte program units. Macros and checks only; no code.
 */
#ifndef FCN_FLASH_TABLE_H
#define FCN_FLASH_TABLE_H

#include "image/image.h"

#define FLASH_TABLE_SECTOR_SIZE  4096U
#define FLASH_TABLE_PAGE_SIZE    256U
#define FLASH_TABLE_UNIT_SIZE    8U
#define FLASH_TABLE_META_OFFSET  0x000000U
#define FLASH_TABLE_META_SIZE    0x002000U
#define FLASH_TABLE_SLOT_A       0x002000U
#define FLASH_TABLE_SLOT_B       0x102000U
#define FLASH_TABLE_SLOT_SIZE    0x100000U
#define FLASH_TABLE_SIZE         0x202000U
#define FLASH_TABLE_SECTOR_COUNT (FLASH_TABLE_SIZE / FLASH_TABLE_SECTOR_SIZE)

_Static_assert((FLASH_TABLE_SECTOR_SIZE & (FLASH_TABLE_SECTOR_SIZE - 1U)) == 0U,
               "the sector size is a power of two");
_Static_assert((FLASH_TABLE_PAGE_SIZE & (FLASH_TABLE_PAGE_SIZE - 1U)) == 0U,
               "the page size is a power of two");
_Static_assert((FLASH_TABLE_UNIT_SIZE & (FLASH_TABLE_UNIT_SIZE - 1U)) == 0U,
               "the unit size is a power of two");
_Static_assert((FLASH_TABLE_UNIT_SIZE <= FLASH_TABLE_PAGE_SIZE) &&
                   (FLASH_TABLE_PAGE_SIZE <= FLASH_TABLE_SECTOR_SIZE),
               "units in pages in sectors");
_Static_assert(FLASH_TABLE_META_OFFSET < FLASH_TABLE_SLOT_A, "the metadata come before the slots");
_Static_assert((FLASH_TABLE_META_OFFSET % FLASH_TABLE_SECTOR_SIZE) == 0U,
               "the metadata start at a sector");
_Static_assert(FLASH_TABLE_META_SIZE == (2U * FLASH_TABLE_SECTOR_SIZE),
               "lib/boot uses two metadata sectors in turn");
_Static_assert(FLASH_TABLE_SLOT_A == (FLASH_TABLE_META_OFFSET + FLASH_TABLE_META_SIZE),
               "slot A follows the metadata");
_Static_assert((FLASH_TABLE_SLOT_SIZE % FLASH_TABLE_SECTOR_SIZE) == 0U, "a slot is whole sectors");
_Static_assert(FLASH_TABLE_SLOT_SIZE >= 0x100000U,
               "a slot holds 1 MiB, the largest build of the node");
_Static_assert(FLASH_TABLE_SLOT_B == (FLASH_TABLE_SLOT_A + FLASH_TABLE_SLOT_SIZE),
               "slot B follows slot A");
_Static_assert(FLASH_TABLE_SIZE == (FLASH_TABLE_SLOT_B + FLASH_TABLE_SLOT_SIZE),
               "the device is the three areas, nothing more");
/* An erase of a slot must never touch the metadata, nor one slot's the other: the areas do not
 * overlap. */
_Static_assert((FLASH_TABLE_META_OFFSET + FLASH_TABLE_META_SIZE) <= FLASH_TABLE_SLOT_A,
               "the metadata end before slot A");
_Static_assert((FLASH_TABLE_META_OFFSET + FLASH_TABLE_META_SIZE) <= FLASH_TABLE_SLOT_B,
               "the metadata end before slot B");
_Static_assert((FLASH_TABLE_SLOT_A + FLASH_TABLE_SLOT_SIZE) <= FLASH_TABLE_SLOT_B,
               "slot A ends before slot B");
/* lib/image's payload starts after its 256-byte header, on a page, and 256-aligned: on a target
 * the payload begins with the vector table, and the Cortex-M3's VTOR needs the table aligned to
 * its size rounded up to a power of two (48 entries, 192 bytes: 256). */
_Static_assert(((FLASH_TABLE_SLOT_A + IMAGE_PAYLOAD_OFFSET) % FLASH_TABLE_PAGE_SIZE) == 0U,
               "a payload starts on a page");
_Static_assert(((FLASH_TABLE_SLOT_A + IMAGE_PAYLOAD_OFFSET) % 256U) == 0U,
               "slot A's payload is 256-aligned");
_Static_assert(((FLASH_TABLE_SLOT_B + IMAGE_PAYLOAD_OFFSET) % 256U) == 0U,
               "slot B's payload is 256-aligned");

#endif /* FCN_FLASH_TABLE_H */
