/* SPDX-License-Identifier: MIT */
/*
 * Linker script of the unit-test programs on QEMU's mps2-an385 (tests/cm3/unit_runtime.c).
 *
 * Every memory of the AN385 in QEMU is RAM. QEMU loads the program's ELF with -kernel: code and
 * the initial values of .data into SSRAM1 from 0x0, where the Cortex-M3 finds its vector table
 * at reset. SSRAM2/3 is the RAM, laid out from the bottom up as
 *
 *   0x20000000  handler stack (MSP), 4 KiB: the exception handlers only. Below it nothing is
 *               mapped, so a handler that overflows it faults instead of writing memory.
 *   0x20001000  .data, .bss, then the heap (newlib's stdio buffers) up to the guard
 *               guard, 4 KiB, no access through the MPU: a main stack that overflows faults
 *               there instead of writing the heap or .bss
 *               main stack (PSP), 256 KiB, up to the top of SSRAM2/3 at 0x20400000
 *
 * The test programs are a QEMU-only arrangement: the largest has about 2.7 MB of .bss
 * (test_boot_libflash), which no real Cortex-M3 part offers.
 */
ENTRY(Reset_Handler)

MEMORY
{
    SSRAM1 (rx)   : ORIGIN = 0x00000000, LENGTH = 4M
    SSRAM23 (rwx) : ORIGIN = 0x20000000, LENGTH = 4M
}

HANDLER_STACK_SIZE = 4K;
MAIN_STACK_SIZE = 256K;
MAIN_STACK_GUARD_SIZE = 4K; /* a power of two, at an address aligned to it (an MPU region) */
MIN_HEAP_SIZE = 16K;

__main_stack_top = ORIGIN(SSRAM23) + LENGTH(SSRAM23);
__main_stack_bottom = __main_stack_top - MAIN_STACK_SIZE;
__main_stack_guard = __main_stack_bottom - MAIN_STACK_GUARD_SIZE;

SECTIONS
{
    .vectors : {
        KEEP(*(.vectors))
    } > SSRAM1

    .text : {
        __text_start = .;
        *(.text .text.*)
        *(.rodata .rodata.*)
        . = ALIGN(4);
        __text_end = .;
    } > SSRAM1

    .ARM.extab : { *(.ARM.extab* .gnu.linkonce.armextab.*) } > SSRAM1
    .ARM.exidx : {
        __exidx_start = .;
        *(.ARM.exidx* .gnu.linkonce.armexidx.*)
        __exidx_end = .;
    } > SSRAM1

    .handler_stack (NOLOAD) : {
        . += HANDLER_STACK_SIZE;
        __handler_stack_top = .;
    } > SSRAM23

    .data : {
        . = ALIGN(4);
        __data_start = .;
        *(.data .data.*)
        . = ALIGN(4);
        __data_end = .;
    } > SSRAM23 AT > SSRAM1
    __data_load = LOADADDR(.data);

    .bss (NOLOAD) : {
        . = ALIGN(4);
        __bss_start = .;
        *(.bss .bss.* COMMON)
        . = ALIGN(4);
        __bss_end = .;
    } > SSRAM23

    . = ALIGN(8);
    __heap_start = .;
    end = .; /* newlib's name for the start of the heap */
    __heap_end = __main_stack_guard; /* the runtime's _sbrk() stops here */

    ASSERT(ADDR(.vectors) == 0, "the vector table has to be at 0x0, where the CPU reads it at reset")
    ASSERT(SIZEOF(.vectors) == 192, "the vector table has 48 words: 16 exceptions and 32 interrupts")
    ASSERT(ADDR(.handler_stack) == ORIGIN(SSRAM23), "the handler stack is at the bottom of RAM")
    ASSERT(__main_stack_guard % MAIN_STACK_GUARD_SIZE == 0, "the guard is not aligned to its size")
    ASSERT(__heap_start + MIN_HEAP_SIZE <= __main_stack_guard, "RAM: .data and .bss leave too little heap")
}
