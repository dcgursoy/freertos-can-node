/* SPDX-License-Identifier: MIT */
/*
 * The bootloader, fcn_boot_cm3 (platform/cm3/boot_main_cm3.c), in BOOT at 0x0, where the
 * Cortex-M3 reads its vector table at every reset. QEMU loads it with -kernel by each segment's
 * physical address (p_paddr): the code, the constants and .data's initial values, all in BOOT.
 * .bss and the stack are NOLOAD and in no segment (:NONE): nothing of the bootloader may reach
 * into RAM through QEMU's loader, which writes every loaded segment back at a reset, and the
 * segments are named (PHDRS) so that ld adds none of its own (tests/target/test_link_contract.py
 * checks every segment).
 *
 * RAM: .data and .bss from 0x20000000, the 8 KiB main stack below the cell, painted by the
 * reset handler so that the bootloader can report its peak. The image that the bootloader
 * starts takes all of RAM again for itself.
 */
INCLUDE memory.ld

ENTRY(Reset_Handler)

STACK_SIZE = 8K;
__stack_top = __cm3_ram_top;
__stack_bottom = __stack_top - STACK_SIZE;

/* Two loaded segments, both read from BOOT: the code with its table and constants, and .data's
 * initial values (at their RAM address, loaded from BOOT: p_paddr). */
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
    } > BOOT :text

    .text : {
        *(.text .text.*)
        *(.rodata .rodata.*)
        . = ALIGN(4);
    } > BOOT

    .ARM.extab : { *(.ARM.extab* .gnu.linkonce.armextab.*) } > BOOT
    .ARM.exidx : { *(.ARM.exidx* .gnu.linkonce.armexidx.*) } > BOOT

    .data : {
        . = ALIGN(4);
        __data_start = .;
        *(.data .data.*)
        . = ALIGN(4);
        __data_end = .;
    } > RAM AT > BOOT :data
    __data_load = LOADADDR(.data);

    .bss (NOLOAD) : {
        . = ALIGN(4);
        __bss_start = .;
        *(.bss .bss.* COMMON)
        . = ALIGN(4);
        __bss_end = .;
    } > RAM :NONE

    /* No heap: newlib's _sbrk() is a fatal error (cm3_syscalls.c). */
    end = __bss_end;

    ASSERT(ADDR(.vectors) == 0, "the bootloader's vector table has to be at 0x0, the reset VTOR")
    ASSERT(SIZEOF(.vectors) == 192, "the vector table has 48 words: 16 exceptions, 32 interrupts")
    ASSERT(__data_load + SIZEOF(.data) <= ORIGIN(BOOT) + LENGTH(BOOT), "the bootloader is larger than BOOT (64 KiB)")
    ASSERT(__bss_end <= __stack_bottom, "RAM: the bootloader's .data and .bss reach into its stack")
}
