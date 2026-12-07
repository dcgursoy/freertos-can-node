/* SPDX-License-Identifier: MIT */
#include "cm3_reset.h"

#include <stdbool.h>
#include <stddef.h>

#include "cm3_cpu.h"
#include "cm3_regs.h"
#include "cm3_retained.h"
#include "cm3_startup.h"
#include "cm3_uart.h"
#include "retained_cell.h"

/* Exception numbers (IPSR). */
#define EXC_NMI        2U
#define EXC_HARDFAULT  3U
#define EXC_USAGEFAULT 6U

/* The 8 words the CPU stacks: r0-r3, r12, lr, pc, xpsr. */
#define FRAME_WORDS 8U
#define FRAME_LR    5U
#define FRAME_PC    6U

static cm3_reset_report_fn s_report;
static bool s_resetting;

void cm3_reset_set_report(cm3_reset_report_fn report)
{
    s_report = report;
}

_Noreturn void cm3_system_reset(void)
{
    cm3_uart_drain(UART0_BASE);
    cm3_barrier();
    SCB_AIRCR = AIRCR_VECTKEY | AIRCR_SYSRESETREQ;
    cm3_barrier();

    for (;;) {
        /* the reset takes effect */
    }
}

_Noreturn void plat_reset(plat_reset_reason_t reason)
{
    (void)cm3_irq_save();

    if (s_resetting) {
        /* Another reset is under way (this is an NMI or a fault in it): let it finish. */
        for (;;) {
            cm3_wfi();
        }
    }
    s_resetting = true;

    /* The report first (the node's, reset_report() in node_main_cm3.c: UART1's ring sent, what
     * its log ring still holds, the stack report, its counts), so that the reset's own line is
     * the last one. */
    if (s_report != NULL) {
        s_report(reason);
    }

    cm3_uart_puts(UART0_BASE, "reset: ");
    cm3_uart_puts(UART0_BASE, retained_reason_name(reason));
    cm3_uart_puts(UART0_BASE, "\n");

    cm3_retained_note_reset(reason);
    cm3_system_reset();
}

/* ------------------------------------------------------------------------ the FATAL line */
/* Put together without the C library and without static data: a fault may come from inside the
 * library, or before .data and .bss are set up. */
typedef struct {
    char text[200];
    size_t length;
} line_t;

static void put_text(line_t *line, const char *text)
{
    size_t i = 0U;

    while ((text[i] != '\0') && (line->length < (sizeof(line->text) - 1U))) {
        line->text[line->length] = text[i];
        line->length++;
        i++;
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
    static const char *const names[] = {"thread mode", "reset",    "watchdog",  "HardFault",
                                        "MemManage",   "BusFault", "UsageFault"};
    const char *name = "unexpected exception";

    if (number < (uint32_t)(sizeof(names) / sizeof(names[0]))) {
        name = names[number];
    }

    return name;
}

/* The frame can be read without a fault: 8 words in the RAM programs use. */
static bool frame_readable(const uint32_t *frame)
{
    const uint32_t sp = (uint32_t)(uintptr_t)frame;

    return (sp >= CM3_RAM_START) && (sp <= (CM3_RETAINED_ADDR - (FRAME_WORDS * 4U))) &&
           ((sp % 4U) == 0U);
}

_Noreturn void cm3_exception(const uint32_t *frame, uint32_t exc_return)
{
    const uint32_t ipsr = cm3_ipsr();
    line_t line;

    /* The watchdog's NMI: the reason first, sealed, so that a reset at the watchdog's second
     * expiry, should anything below fail, finds it. */
    if (ipsr == EXC_NMI) {
        cm3_retained_note_reset(PLAT_RESET_WATCHDOG);
    }

    /* What was logged before the failure comes out before its line (cm3_reset.h). */
    cm3_fatal_flush();

    line.length = 0U;
    put_text(&line, "FATAL ");
    put_text(&line, exception_name(ipsr));
    if (ipsr == EXC_NMI) {
        put_text(&line, ": not kicked, NMI at the first expiry:");
    } else if ((ipsr >= EXC_HARDFAULT) && (ipsr <= EXC_USAGEFAULT)) {
        put_hex(&line, ": cfsr ", SCB_CFSR);
        put_hex(&line, " hfsr ", SCB_HFSR);
        put_hex(&line, " mmfar ", SCB_MMFAR);
        put_hex(&line, " bfar ", SCB_BFAR);
    } else {
        put_hex(&line, " ", ipsr);
        put_text(&line, ":");
    }
    if (frame_readable(frame)) {
        put_hex(&line, " pc ", frame[FRAME_PC]);
        put_hex(&line, " lr ", frame[FRAME_LR]);
    } else {
        put_text(&line, " pc ? lr ?");
    }
    put_hex(&line, " sp ", (uint32_t)(uintptr_t)frame);
    put_hex(&line, " exc_return ", exc_return);
    put_text(&line, "\n");
    cm3_uart_write(UART0_BASE, line.text, line.length);

    if (ipsr != EXC_NMI) {
        cm3_retained_note_reset(PLAT_RESET_IMAGE_FAULT);
    }
    cm3_system_reset();
}
