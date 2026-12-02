/* SPDX-License-Identifier: MIT */
/*
 * The memory of QEMU's mps2-an385 as every program of platform/cm3 sees it: the bootloader
 * (boot.ld) and the images of both slots (image.ld). INCLUDEd by each, so that the retained
 * cell has one address in all of them: the bootloader writes the hand-off where the image reads
 * it, and the image records its reset reason where the next start of the bootloader reads it.
 *
 *   BOOT      0x00000000  64 KiB   the bootloader: vector table, code, constants, .data's image.
 *                                  QEMU loads it from the ELF (-kernel) and writes it back at
 *                                  every reset, so nothing can change it: a write-protected boot
 *                                  sector.
 *   RAM       0x20000000  128 KiB - 256: .data, .bss and the main stack at its top, of the
 *                                  program that runs (the bootloader, then the image).
 *   RETAINED  0x2001FF00  256 B    the retained cell (plat_retained.h): never loaded, never
 *                                  zeroed by a program, kept by QEMU across SYSRESETREQ and the
 *                                  watchdog's reset; zero in a new QEMU process, which reads as
 *                                  a power-on.
 *   FLASH     0x21000000  0x202000 the flash device (platform/common/flash_table.h) over the
 *                                  16 MiB PSRAM, which the harness backs with a file. Images run
 *                                  from it in place: slot A's payload at 0x21002100, slot B's at
 *                                  0x21102100. Nothing is ever loaded into it from an ELF: a
 *                                  loaded blob would come back at every reset.
 */
MEMORY
{
    BOOT (rx)     : ORIGIN = 0x00000000, LENGTH = 64K
    RAM (rwx)     : ORIGIN = 0x20000000, LENGTH = 128K - 256
    RETAINED (rw) : ORIGIN = 0x2001FF00, LENGTH = 256
    FLASH (rx)    : ORIGIN = 0x21000000, LENGTH = 0x202000
}

/* The top of the main stack: the end of RAM, directly below the cell. */
__cm3_ram_top = ORIGIN(RAM) + LENGTH(RAM);

SECTIONS
{
    /* NOLOAD: a section without file data. :NONE: in no segment either (GNU ld would otherwise
     * give it a PT_LOAD of its own, with a memory size and no file data), so that nothing of an
     * ELF describes the cell to QEMU's loader, which writes every loaded segment back at a
     * reset. Every script that INCLUDEs this file names its own segments (PHDRS). */
    .retained (NOLOAD) : {
        KEEP(*(.retained .retained.*))
    } > RETAINED :NONE
}

ASSERT(ADDR(.retained) == 0x2001FF00, "the retained cell has to be at 0x2001FF00 in every program")
ASSERT(__cm3_ram_top == 0x2001FF00, "the main stack ends where the cell begins")
