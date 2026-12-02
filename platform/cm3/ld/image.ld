/* SPDX-License-Identifier: MIT */
/*
 * An image that runs in place from a slot of the flash: the node (M5) and the test payloads
 * (tests/cm3/payload). Not used on its own: image_a.ld and image_b.ld define the region SLOT,
 * the slot's payload (its start + 256, after lib/image's header), and INCLUDE this file. One set
 * of objects is linked twice, once per slot: the code is not position-independent.
 *
 * The ELF never goes to QEMU. It becomes a payload with `objcopy -O binary` (from the vector
 * table on: the first byte of the payload is word 0 of the table), which fcn_tools.image packs
 * behind a header for the slot, and the flash tool writes it into the flash file. Nothing of it
 * may lie outside SLOT but .bss and the stack, which are NOLOAD.
 *
 * RAM: .data and .bss from 0x20000000, the 4 KiB main stack (the handlers', and main()'s before
 * the scheduler) below the cell, painted by the reset handler.
 */
INCLUDE memory.ld

ENTRY(Reset_Handler)

STACK_SIZE = 4K;
__stack_top = __cm3_ram_top;
__stack_bottom = __stack_top - STACK_SIZE;

/* Named segments, so that ld adds none of its own: the code with its table and constants, and
 * .data's initial values (loaded from SLOT: p_paddr). .bss is NOLOAD and in no segment (:NONE),
 * like the cell (memory.ld). */
PHDRS
{
    text PT_LOAD;
    data PT_LOAD;
}

SECTIONS
{
    .vectors : {
        __vectors_start = .;
        KEEP(*(.vectors))
    } > SLOT :text

    .text : {
        *(.text .text.*)
        *(.rodata .rodata.*)
        . = ALIGN(4);
    } > SLOT

    .ARM.extab : { *(.ARM.extab* .gnu.linkonce.armextab.*) } > SLOT
    .ARM.exidx : { *(.ARM.exidx* .gnu.linkonce.armexidx.*) } > SLOT

    .data : {
        . = ALIGN(4);
        __data_start = .;
        *(.data .data.*)
        . = ALIGN(4);
        __data_end = .;
    } > RAM AT > SLOT :data
    __data_load = LOADADDR(.data);
    __image_end = __data_load + SIZEOF(.data);

    .bss (NOLOAD) : {
        . = ALIGN(4);
        __bss_start = .;
        *(.bss .bss.* COMMON)
        . = ALIGN(4);
        __bss_end = .;
    } > RAM :NONE

    end = __bss_end;

    ASSERT(ADDR(.vectors) == ORIGIN(SLOT), "the vector table has to start the payload")
    ASSERT(ORIGIN(SLOT) % 256 == 0, "VTOR needs the 192-byte table 256-aligned")
    ASSERT(SIZEOF(.vectors) == 192, "the vector table has 48 words: 16 exceptions, 32 interrupts")
    ASSERT(__image_end <= ORIGIN(SLOT) + LENGTH(SLOT), "the image is larger than its slot")
    ASSERT(__bss_end <= __stack_bottom, "RAM: the image's .data and .bss reach into its stack")
}
