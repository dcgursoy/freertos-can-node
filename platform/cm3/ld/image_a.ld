/* SPDX-License-Identifier: MIT */
/*
 * An image for slot A: its payload at the CPU address of the slot (device offset 0x002000, at
 * 0x21000000) + 256, after lib/image's header; the slot's 1 MiB less that header. The rest is
 * image.ld's.
 */
MEMORY
{
    SLOT (rx) : ORIGIN = 0x21002100, LENGTH = 1M - 256
}

INCLUDE image.ld
