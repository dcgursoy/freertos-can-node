/* SPDX-License-Identifier: MIT */
/*
 * The vector table and the reset handler of every program of platform/cm3 (cm3_startup.h), and
 * the entry of every exception that ends a run (cm3_reset.c reports it). Linked as an object
 * library, so that the table is always part of the program.
 */
#include "cm3_startup.h"

#include <stddef.h>
#include <stdint.h>

#include "cm3_cpu.h"
#include "cm3_regs.h"
#include "cm3_reset.h"
#include "platform.h"

/* From the linker script (ld/boot.ld, ld/image.ld). Each symbol marks an address, not an object:
 * the code walks the areas by index from their start. */
extern uint32_t __data_load[];
extern uint32_t __data_start[];
extern uint32_t __data_end[];
extern uint32_t __bss_start[];
extern uint32_t __bss_end[];
extern uint32_t __stack_bottom[];
extern uint32_t __stack_top[];

int main(void);
void cm3_exception_entry(void);

/* The handlers a program may define; without a definition, the entry of an unexpected exception
 * (cm3_reset.h). The FreeRTOS port's three, in programs that run the kernel, are mapped onto
 * the SVC, PendSV and SysTick names by config/cm3/FreeRTOSConfig.h. */
void NMI_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void SVC_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void PendSV_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void SysTick_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void UART0_TX_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void UART1_RX_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void UART1_TX_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void TIMER0_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void TIMER1_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));
void IRQ31_Handler(void) __attribute__((weak, alias("cm3_exception_entry")));

/* The fatal paths' flush (cm3_reset.h), for a program without the node's log ring: it writes
 * every line polled, so there is nothing to flush. The ring (cm3_log_ring.c) replaces it. */
__attribute__((weak)) void cm3_fatal_flush(void)
{
}

_Noreturn void cm3_start(uint32_t msp, uint32_t primask, uint32_t control);

static cm3_entry_state_t s_entry;

/* The number of words from `start` up to `end`, two symbols of the linker script. */
static size_t words_between(const uint32_t *start, const uint32_t *end)
{
    return (size_t)(((uintptr_t)end - (uintptr_t)start) / sizeof(uint32_t));
}

/* -------------------------------------------------------------------------- vector table */
#define ENTRY(handler) ((uintptr_t)(handler))
#define EXCEPTION      ENTRY(cm3_exception_entry)
#define RESERVED       0U
#define IRQS_4         EXCEPTION, EXCEPTION, EXCEPTION, EXCEPTION

__attribute__((section(".vectors"), used)) static const uintptr_t s_vectors[48] = {
    ENTRY(__stack_top),      /* 0: initial MSP, the end of RAM below the retained cell */
    ENTRY(Reset_Handler),    /* 1: reset */
    ENTRY(NMI_Handler),      /* 2: NMI, the watchdog's first expiry */
    EXCEPTION,               /* 3: HardFault */
    EXCEPTION,               /* 4: MemManage */
    EXCEPTION,               /* 5: BusFault */
    EXCEPTION,               /* 6: UsageFault */
    RESERVED,                /* 7 */
    RESERVED,                /* 8 */
    RESERVED,                /* 9 */
    RESERVED,                /* 10 */
    ENTRY(SVC_Handler),      /* 11: SVCall */
    EXCEPTION,               /* 12: DebugMonitor */
    RESERVED,                /* 13 */
    ENTRY(PendSV_Handler),   /* 14: PendSV */
    ENTRY(SysTick_Handler),  /* 15: SysTick */
    EXCEPTION,               /* 16: IRQ 0, UART0 RX */
    ENTRY(UART0_TX_Handler), /* 17: IRQ 1, UART0 TX */
    ENTRY(UART1_RX_Handler), /* 18: IRQ 2, UART1 RX */
    ENTRY(UART1_TX_Handler), /* 19: IRQ 3, UART1 TX */
    IRQS_4,                  /* 20-23: IRQ 4-7 */
    ENTRY(TIMER0_Handler),   /* 24: IRQ 8, timer 0 */
    ENTRY(TIMER1_Handler),   /* 25: IRQ 9, timer 1: cm3_can.c's one-shot, the RTOS self-test */
    EXCEPTION,               /* 26: IRQ 10 */
    EXCEPTION,               /* 27: IRQ 11 */
    IRQS_4,                  /* 28-31: IRQ 12-15 */
    IRQS_4,                  /* 32-35: IRQ 16-19 */
    IRQS_4,                  /* 36-39: IRQ 20-23 */
    IRQS_4,                  /* 40-43: IRQ 24-27 */
    EXCEPTION,               /* 44: IRQ 28 */
    EXCEPTION,               /* 45: IRQ 29 */
    EXCEPTION,               /* 46: IRQ 30 */
    ENTRY(IRQ31_Handler),    /* 47: IRQ 31, software-pended: cm3_can.c, the RTOS self-test */
};

/* ----------------------------------------------------------------------------- exceptions */
/* Hand the stacked frame (on the stack EXC_RETURN names) and EXC_RETURN to cm3_exception(),
 * which runs on the main stack. In assembly: it must not touch the stack before it has read it. */
__attribute__((naked)) void cm3_exception_entry(void)
{
    __asm__ volatile("tst lr, #4\n"
                     "ite eq\n"
                     "mrseq r0, msp\n"
                     "mrsne r0, psp\n"
                     "mov r1, lr\n"
                     "b cm3_exception\n");
}

/* --------------------------------------------------------------------------------- reset */
const cm3_entry_state_t *cm3_startup_entry(void)
{
    return &s_entry;
}

uint32_t cm3_msp_size_bytes(void)
{
    return (uint32_t)words_between(__stack_bottom, __stack_top) * (uint32_t)sizeof(uint32_t);
}

uint32_t cm3_msp_peak_bytes(void)
{
    const size_t words = words_between(__stack_bottom, __stack_top);
    size_t unused = 0U;

    while ((unused < words) && (__stack_bottom[unused] == CM3_STACK_PAINT)) {
        unused++;
    }

    return (uint32_t)(words - unused) * (uint32_t)sizeof(uint32_t);
}

/* Paint the main stack from its bottom up to 256 bytes below the stack pointer: the frames above
 * that are this handler's and in use. Each store is volatile, so that the compiler does not turn
 * the loop into a call of memset(), whose own frame would lie in the area it fills. */
static void paint_stack(void)
{
    volatile uint32_t *const bottom = __stack_bottom;
    const uint32_t limit = cm3_msp() - 256U;
    const size_t words = words_between(__stack_bottom, __stack_top);

    for (size_t i = 0U; (i < words) && (((uint32_t)(uintptr_t)&bottom[i]) < limit); i++) {
        bottom[i] = CM3_STACK_PAINT;
    }
}

uint32_t cm3_vector_table(void)
{
    return (uint32_t)(uintptr_t)s_vectors;
}

void cm3_msp_repaint_all(void)
{
    volatile uint32_t *const bottom = __stack_bottom;
    const size_t words = words_between(__stack_bottom, __stack_top);

    for (size_t i = 0U; i < words; i++) {
        bottom[i] = CM3_STACK_PAINT;
    }
}

/* The reset handler proper: `msp`, `primask` and `control` as the CPU entered Reset_Handler. */
_Noreturn void cm3_start(uint32_t msp, uint32_t primask, uint32_t control)
{
    const uint32_t found = SCB_VTOR;
    const uint32_t own = (uint32_t)(uintptr_t)s_vectors;
    const size_t data_words = words_between(__data_start, __data_end);
    const size_t bss_words = words_between(__bss_start, __bss_end);

    if (found != own) {
        SCB_VTOR = own;
        cm3_barrier();
    }

    for (size_t i = 0U; i < data_words; i++) {
        __data_start[i] = __data_load[i];
    }
    for (size_t i = 0U; i < bss_words; i++) {
        __bss_start[i] = 0U;
    }
    s_entry.vtor = found;
    s_entry.msp = msp;
    s_entry.primask = primask;
    s_entry.control = control;
    paint_stack();

    /* The faults by name instead of all as HardFault. */
    SCB_SHCSR = SCB_SHCSR | SHCSR_MEMFAULTENA | SHCSR_BUSFAULTENA | SHCSR_USGFAULTENA;

    (void)main();
    plat_reset(PLAT_RESET_IMAGE_FAULT);
}

/* The entry of every program. In assembly: the stack pointer, PRIMASK and CONTROL are read
 * before any compiled code could push to the stack or change them, so that a program can report
 * the state its start was given (cm3_startup_entry()). */
__attribute__((naked)) void Reset_Handler(void)
{
    __asm__ volatile("mrs r0, msp\n"
                     "mrs r1, primask\n"
                     "mrs r2, control\n"
                     "b cm3_start\n");
}
