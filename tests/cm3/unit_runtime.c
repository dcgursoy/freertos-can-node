/* SPDX-License-Identifier: MIT */
/*
 * The runtime of the unit-test programs on the Cortex-M3 of QEMU's mps2-an385: the vector
 * table, the reset handler, the fault handlers and the C library's hooks. tools/cm3_run.py runs
 * each program in QEMU and reads what this file prints. Linked into every program by
 * fcn_add_unit_test() (cmake/FcnHelpers.cmake) together with unit.ld.
 *
 * The test's main() runs in Thread mode on the process stack (PSP), as a FreeRTOS task does,
 * and the handlers on the main stack (MSP). Below the process stack lies a 4 KiB region that
 * the MPU forbids, so that a test that overflows its stack faults instead of writing the heap or
 * .bss below it.
 *
 * Faults are made visible. Division by zero traps (CCR.DIV_0_TRP), as it does on the host, where
 * the CPU raises SIGFPE; without the trap an M3 returns 0 for x / 0. Unaligned accesses do not
 * trap (CCR.UNALIGN_TRP stays clear): newlib's memcpy() uses unaligned halfword loads, which the
 * M3 supports. MemManage, BusFault and UsageFault have handlers of their own instead of all
 * ending in HardFault, so that the report names the fault. Every handler prints one line
 *
 *   FATAL <exception>: cfsr 0x.. hfsr 0x.. mmfar 0x.. bfar 0x.. pc 0x.. lr 0x.. sp 0x..
 *                      exc_return 0x..
 *
 * with the PC and LR of the frame the CPU stacked, through semihosting, and ends the program
 * with status FAULT_EXIT_STATUS. When the CPU could not stack the frame (MSTKERR, STKERR), the
 * PC and LR are lost: the line says so, and when the stack pointer is in the guard it adds the
 * first word above the guard that is a return address into the program's code, which is where
 * the deepest call of the overflowing stack came from.
 *
 * Standard output and the exit status go to QEMU through newlib's semihosting library (rdimon):
 * QEMU's -semihosting-config enable=on,target=native writes the output to its own and exits
 * with main()'s return value. After main() the program prints how much of its main stack it
 * used ("cm3: stack peak"), from the paint the reset handler put on it, and its exit status
 * ("cm3: exit status"), which tells the runner that the program did end by returning from
 * main().
 */
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* The exit status of a program that faulted. Unity's exit status is the number of failed
 * tests, so tools/cm3_run.py tells a fault by its FATAL line, not by this number. */
#define FAULT_EXIT_STATUS 70U

#define STACK_PAINT 0xA5A5A5A5U

/* System control block and MPU (ARMv7-M). A register is at a fixed address, which only a
 * conversion of that integer to a pointer can reach. */
/* NOLINTNEXTLINE(performance-no-int-to-ptr): memory-mapped registers */
#define REG(address) (*(volatile uint32_t *)(address))
#define SCB_VTOR     REG(0xE000ED08U)
#define SCB_CCR      REG(0xE000ED14U)
#define SCB_SHCSR    REG(0xE000ED24U)
#define SCB_CFSR     REG(0xE000ED28U)
#define SCB_HFSR     REG(0xE000ED2CU)
#define SCB_MMFAR    REG(0xE000ED34U)
#define SCB_BFAR     REG(0xE000ED38U)
#define MPU_CTRL     REG(0xE000ED94U)
#define MPU_RNR      REG(0xE000ED98U)
#define MPU_RBAR     REG(0xE000ED9CU)
#define MPU_RASR     REG(0xE000EDA0U)

#define CCR_DIV_0_TRP       (1U << 4)
#define SHCSR_MEMFAULTENA   (1U << 16)
#define SHCSR_BUSFAULTENA   (1U << 17)
#define SHCSR_USGFAULTENA   (1U << 18)
#define CFSR_MSTKERR        (1U << 4)
#define CFSR_STKERR         (1U << 12)
#define MPU_CTRL_ENABLE     (1U << 0)
#define MPU_CTRL_PRIVDEFENA (1U << 2) /* the default memory map outside the regions */
#define MPU_RASR_ENABLE     (1U << 0)
#define MPU_RASR_SIZE_4K    (11U << 1) /* 2^(11 + 1) bytes */
#define MPU_RASR_XN         (1U << 28)
/* AP (bits 26:24) 0: no access, privileged or not. */

/* Semihosting operations (Arm's semihosting specification). */
#define SYS_WRITE0           0x04U
#define SYS_EXIT_EXTENDED    0x20U
#define ADP_APPLICATION_EXIT 0x20026U

/* From unit.ld. Each symbol marks an address, not an object, and C compares and subtracts
 * only pointers into the same object: the runtime compares the addresses as integers and walks
 * an area by index (words_between()). */
extern uint32_t __data_load[];
extern uint32_t __data_start[];
extern uint32_t __data_end[];
extern uint32_t __bss_start[];
extern uint32_t __bss_end[];
extern uint32_t __handler_stack_top[];
extern uint32_t __main_stack_top[];
extern uint32_t __main_stack_bottom[];
extern uint32_t __main_stack_guard[];
extern uint32_t __heap_start[];
extern uint32_t __heap_end[];
extern uint32_t __text_start[];
extern uint32_t __text_end[];

int main(void);
extern void initialise_monitor_handles(void); /* rdimon: opens stdin, stdout and stderr */

/* The number of words from `start` up to `end`, two symbols of unit.ld. */
static size_t words_between(const uint32_t *start, const uint32_t *end)
{
    return (size_t)(((uintptr_t)end - (uintptr_t)start) / sizeof(uint32_t));
}

/* Entry points named by the vector table and the C library. */
void Reset_Handler(void);
void Fault_Handler(void);
void fault_report(const uint32_t *frame, uint32_t exc_return);
void *_sbrk(ptrdiff_t increment);
void _init(void);
void _fini(void);

/* Startup files would provide these; the programs are linked with -nostartfiles, and there is
 * nothing to construct or destroy in C. */
void _init(void)
{
}

void _fini(void)
{
}

/* -------------------------------------------------------------------------- vector table */
/* 16 exceptions and the 32 interrupts of QEMU's AN385 NVIC: 48 words, 192 bytes (unit.ld
 * checks both). Every exception and interrupt goes to Fault_Handler: in a unit test each one is
 * unexpected, and the report names it from IPSR. */
#define HANDLER  ((uintptr_t)Fault_Handler)
#define RESERVED 0U
#define IRQS_8   HANDLER, HANDLER, HANDLER, HANDLER, HANDLER, HANDLER, HANDLER, HANDLER
__attribute__((section(".vectors"), used)) static const uintptr_t s_vectors[48] = {
    (uintptr_t)__handler_stack_top, /* 0: initial MSP */
    (uintptr_t)Reset_Handler,       /* 1: reset */
    HANDLER,                        /* 2: NMI */
    HANDLER,                        /* 3: HardFault */
    HANDLER,                        /* 4: MemManage */
    HANDLER,                        /* 5: BusFault */
    HANDLER,                        /* 6: UsageFault */
    RESERVED,                       /* 7 */
    RESERVED,                       /* 8 */
    RESERVED,                       /* 9 */
    RESERVED,                       /* 10 */
    HANDLER,                        /* 11: SVCall */
    HANDLER,                        /* 12: DebugMonitor */
    RESERVED,                       /* 13 */
    HANDLER,                        /* 14: PendSV */
    HANDLER,                        /* 15: SysTick */
    IRQS_8,                         /* 16-23: IRQ 0-7 */
    IRQS_8,                         /* 24-31: IRQ 8-15 */
    IRQS_8,                         /* 32-39: IRQ 16-23 */
    IRQS_8,                         /* 40-47: IRQ 24-31 */
};

/* ------------------------------------------------------------------------- semihosting */
static uint32_t semihost(uint32_t operation, const void *argument)
{
    register uint32_t r0 __asm__("r0") = operation;
    register const void *r1 __asm__("r1") = argument;

    __asm__ volatile("bkpt 0xab" : "+r"(r0) : "r"(r1) : "memory");
    return r0;
}

/* The exit of a program that cannot trust the C library any more (a fault). */
__attribute__((noreturn)) static void semihost_exit(uint32_t status)
{
    const uint32_t block[2] = {ADP_APPLICATION_EXIT, status};

    (void)semihost(SYS_EXIT_EXTENDED, block);
    for (;;) {
    }
}

/* ------------------------------------------------------------------------- fault report */
/* The report is put together without the C library: a fault may come from inside it. */
typedef struct {
    char text[384];
    size_t length;
} line_t;

static void put_text(line_t *line, const char *text)
{
    while ((*text != '\0') && (line->length < (sizeof(line->text) - 2U))) {
        line->text[line->length] = *text;
        line->length++;
        text++;
    }
}

static void put_hex(line_t *line, const char *label, uint32_t value)
{
    static const char digits[] = "0123456789abcdef";
    char text[11];

    text[0] = '0';
    text[1] = 'x';
    for (uint32_t i = 0U; i < 8U; i++) {
        text[2U + i] = digits[(value >> (28U - (4U * i))) & 0xFU];
    }
    text[10] = '\0';
    put_text(line, label);
    put_text(line, text);
}

static const char *exception_name(uint32_t number)
{
    static const char *const names[16] = {"Thread mode",  "Reset",    "NMI",        "HardFault",
                                          "MemManage",    "BusFault", "UsageFault", "Reserved",
                                          "Reserved",     "Reserved", "Reserved",   "SVCall",
                                          "DebugMonitor", "Reserved", "PendSV",     "SysTick"};

    return (number < 16U) ? names[number] : "IRQ";
}

static int in_range(uint32_t address, const uint32_t *start, const uint32_t *end)
{
    return (address >= (uint32_t)(uintptr_t)start) && (address < (uint32_t)(uintptr_t)end);
}

/* A frame of 8 words at `sp` can be read without a fault: it lies in RAM and not in the guard. */
static int frame_readable(uint32_t sp)
{
    const uint32_t ram_start = (uint32_t)(uintptr_t)__handler_stack_top - 4096U;
    const uint32_t guard = (uint32_t)(uintptr_t)__main_stack_guard;
    const uint32_t bottom = (uint32_t)(uintptr_t)__main_stack_bottom;
    const uint32_t top = (uint32_t)(uintptr_t)__main_stack_top;

    return ((sp >= ram_start) && (sp <= (guard - 32U))) || ((sp >= bottom) && (sp <= (top - 32U)));
}

/* The first word above the guard that is a return address into the code (Thumb bit set), up
 * to 1 KiB up; 0 if there is none. */
static uint32_t return_address_above_guard(void)
{
    const size_t words = words_between(__main_stack_bottom, __main_stack_top);

    for (size_t i = 0U; (i < 256U) && (i < words); i++) {
        const uint32_t word = __main_stack_bottom[i];

        if (((word & 1U) != 0U) && in_range(word & ~1U, __text_start, __text_end)) {
            return word;
        }
    }
    return 0U;
}

void fault_report(const uint32_t *frame, uint32_t exc_return)
{
    static line_t line;
    uint32_t ipsr;
    const uint32_t cfsr = SCB_CFSR;
    const uint32_t sp = (uint32_t)(uintptr_t)frame;
    const int in_guard = in_range(sp, __main_stack_guard, __main_stack_bottom);
    /* The frame is there only if the CPU could write it, and it can be read only in RAM outside
     * the guard: reading it anywhere else would fault inside this handler. */
    const int stacked = ((cfsr & (CFSR_MSTKERR | CFSR_STKERR)) == 0U) && frame_readable(sp);

    __asm__ volatile("mrs %0, ipsr" : "=r"(ipsr));
    ipsr &= 0x1FFU;
    line.length = 0U;
    put_text(&line, "FATAL ");
    put_text(&line, exception_name(ipsr));
    if (ipsr >= 16U) {
        put_hex(&line, " ", ipsr - 16U);
    }
    put_hex(&line, ": cfsr ", cfsr);
    put_hex(&line, " hfsr ", SCB_HFSR);
    put_hex(&line, " mmfar ", SCB_MMFAR);
    put_hex(&line, " bfar ", SCB_BFAR);
    if (stacked) {
        put_hex(&line, " pc ", frame[6]);
        put_hex(&line, " lr ", frame[5]);
        put_hex(&line, " psr ", frame[7]);
    } else {
        put_text(&line, " pc ? lr ?");
    }
    put_hex(&line, " sp ", sp);
    put_hex(&line, " exc_return ", exc_return);
    if (!stacked) {
        put_text(&line, "; the frame was not stacked");
    }
    if (in_guard) {
        put_hex(&line, "; sp in the main stack's guard from ",
                (uint32_t)(uintptr_t)__main_stack_guard);
        put_hex(&line, "; return address above the guard ", return_address_above_guard());
    }
    line.text[line.length] = '\n';
    line.text[line.length + 1U] = '\0';
    (void)semihost(SYS_WRITE0, line.text);
    semihost_exit(FAULT_EXIT_STATUS);
}

/* Every exception: hand the stacked frame (on the stack EXC_RETURN names) and EXC_RETURN to
 * fault_report(), which runs on the handler stack. */
__attribute__((naked)) void Fault_Handler(void)
{
    __asm__ volatile("tst lr, #4\n"
                     "ite eq\n"
                     "mrseq r0, msp\n"
                     "mrsne r0, psp\n"
                     "mov r1, lr\n"
                     "b fault_report\n");
}

/* ------------------------------------------------------------------------- the C library */
/* newlib's malloc(), which its stdio uses for buffers, takes memory from here: from the end of
 * .bss up to the guard below the main stack. */
void *_sbrk(ptrdiff_t increment)
{
    static uint8_t *s_break;
    uint8_t *previous;

    if (s_break == NULL) {
        s_break = (uint8_t *)__heap_start;
    }
    previous = s_break;
    if ((increment < 0) ||
        ((size_t)increment > (size_t)((uintptr_t)__heap_end - (uintptr_t)s_break))) {
        errno = ENOMEM;
        /* NOLINTNEXTLINE(performance-no-int-to-ptr): sbrk()'s value for a failure */
        return (void *)-1;
    }
    s_break += increment;
    return previous;
}

/* ------------------------------------------------------------------------------- reset */
static uint32_t main_stack_peak_bytes(void)
{
    const size_t words = words_between(__main_stack_bottom, __main_stack_top);
    size_t unused = 0U;

    while ((unused < words) && (__main_stack_bottom[unused] == STACK_PAINT)) {
        unused++;
    }
    return (uint32_t)(words - unused) * (uint32_t)sizeof(uint32_t);
}

/* Runs on the main stack, in Thread mode. The last line tells tools/cm3_run.py that the program
 * ended by returning from main(), not by a reset or anything else that ends QEMU. */
__attribute__((noreturn, used)) static void run_main(void)
{
    initialise_monitor_handles();
    const int status = main();
    (void)printf("cm3: stack peak %lu of %lu bytes (main stack)\n",
                 (unsigned long)main_stack_peak_bytes(),
                 (unsigned long)((uintptr_t)__main_stack_top - (uintptr_t)__main_stack_bottom));
    (void)printf("cm3: exit status %d\n", status);
    exit(status);
}

/* Switch Thread mode to the process stack, whose pointer is set already, and branch to
 * run_main(). In assembly, so that no compiled code has a frame on the stack being left. */
__attribute__((naked, noreturn)) static void start_on_process_stack(void)
{
    __asm__ volatile("movs r0, #2\n" /* CONTROL.SPSEL: Thread mode uses PSP */
                     "msr control, r0\n"
                     "isb\n"
                     "b run_main\n");
}

void Reset_Handler(void)
{
    const size_t data_words = words_between(__data_start, __data_end);
    const size_t bss_words = words_between(__bss_start, __bss_end);
    const size_t stack_words = words_between(__main_stack_bottom, __main_stack_top);

    for (size_t i = 0U; i < data_words; i++) {
        __data_start[i] = __data_load[i];
    }
    for (size_t i = 0U; i < bss_words; i++) {
        __bss_start[i] = 0U;
    }
    for (size_t i = 0U; i < stack_words; i++) {
        __main_stack_bottom[i] = STACK_PAINT;
    }

    SCB_VTOR = (uint32_t)(uintptr_t)s_vectors;
    SCB_CCR |= CCR_DIV_0_TRP;
    SCB_SHCSR |= SHCSR_MEMFAULTENA | SHCSR_BUSFAULTENA | SHCSR_USGFAULTENA;

    /* MPU region 0: the guard, no access and no execution. Everything else keeps the default
     * memory map. */
    MPU_RNR = 0U;
    MPU_RBAR = (uint32_t)(uintptr_t)__main_stack_guard;
    MPU_RASR = MPU_RASR_XN | MPU_RASR_SIZE_4K | MPU_RASR_ENABLE;
    MPU_CTRL = MPU_CTRL_PRIVDEFENA | MPU_CTRL_ENABLE;
    __asm__ volatile("dsb\n"
                     "isb\n" ::
                         : "memory");

    __asm__ volatile("msr psp, %0" ::"r"(__main_stack_top) : "memory");
    start_on_process_stack();
}
