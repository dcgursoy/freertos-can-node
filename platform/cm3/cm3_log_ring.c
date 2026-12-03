/* SPDX-License-Identifier: MIT */
/*
 * The node's log sink: the ring of cm3_log.h (THE RING), drained by UART0's transmit interrupt.
 * Apart from cm3_log.c, which the bootloader links as well, because this file needs the kernel.
 *
 * The ring is single-consumer: only the drain (UART0_TX_Handler) and, on a fatal path with every
 * interrupt masked or in a fault or the NMI, cm3_log_panic() take bytes out, and only they write
 * s_tail. The writers are serialised by a critical section, which also holds off the drain (its
 * priority, CM3_PRIO_UART, is below configMAX_SYSCALL_INTERRUPT_PRIORITY), and only they write
 * s_head. The two counts run freely and are 32-bit words, which the Cortex-M3 reads and writes
 * whole: a writer that reads s_tail while the drain moves it sees less room than there is, never
 * more, and the drain sees a line only once s_head has moved past it, after its bytes were
 * stored. Every access to the ring and to the counts is volatile, so the compiler keeps them in
 * that order.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "task.h"

#include "cm3_cpu.h"
#include "cm3_log.h"
#include "cm3_regs.h"
#include "cm3_reset.h"
#include "cm3_uart.h"
#include "platform.h"

#define RING_MASK (CM3_LOG_RING_BYTES - 1U)
/* s_live once cm3_log_start_ring() has run in this start ("RING"). */
#define RING_LIVE 0x474E4952U

_Static_assert((CM3_LOG_RING_BYTES & RING_MASK) == 0U, "the ring's size is a power of two");
_Static_assert(LOG_LINE_MAX < CM3_LOG_RING_BYTES, "a line fits into the ring");

static volatile uint8_t s_ring[CM3_LOG_RING_BYTES];
static volatile uint32_t s_head; /* bytes put in, ever (the writers') */
static volatile uint32_t s_tail; /* bytes taken out, ever (the drain's) */
static volatile bool s_panic;    /* a fatal path runs: every line polled */
static volatile uint32_t s_live; /* RING_LIVE: the ring is set up (cm3_fatal_flush()) */
static cm3_log_stats_t s_stats;  /* written inside the writers' critical section */

/* Send what the ring holds, polled, with every interrupt masked (the caller's). */
static void flush_polled(void)
{
    uint32_t tail = s_tail;

    while (tail != s_head) {
        const char byte = (char)s_ring[tail & RING_MASK];

        cm3_uart_write(UART0_BASE, &byte, 1U);
        tail++;
        s_tail = tail;
    }
}

/* Copy one line into the ring, or count it dropped. In the writers' critical section. */
static bool put_line(const char *line, uint32_t len)
{
    const uint32_t head = s_head;
    const uint32_t used = head - s_tail;
    bool put = false;

    if (len <= (CM3_LOG_RING_BYTES - used)) {
        for (uint32_t i = 0U; i < len; i++) {
            s_ring[(head + i) & RING_MASK] = (uint8_t)line[i];
        }
        s_head = head + len;
        s_stats.lines++;
        if ((used + len) > s_stats.peak_bytes) {
            s_stats.peak_bytes = used + len;
        }
        put = true;
    } else {
        s_stats.dropped++;
        s_stats.dropped_bytes += len;
    }

    return put;
}

static void ring_sink(const char *line, size_t len)
{
    if (s_panic || (xTaskGetSchedulerState() == taskSCHEDULER_NOT_STARTED)) {
        cm3_log_polled_sink(line, len);
    } else {
        /* lib/log hands over at most LOG_LINE_MAX bytes. */
        const uint32_t bytes = (len < LOG_LINE_MAX) ? (uint32_t)len : LOG_LINE_MAX;
        bool put;

        if (cm3_ipsr() != 0U) {
            const UBaseType_t saved = taskENTER_CRITICAL_FROM_ISR();

            put = put_line(line, bytes);
            taskEXIT_CRITICAL_FROM_ISR(saved);
        } else {
            taskENTER_CRITICAL();
            put = put_line(line, bytes);
            taskEXIT_CRITICAL();
        }

        if (put) {
            /* The drain runs once nothing more urgent does: the transmitter raises its
             * interrupt only after a byte has been sent, so the first one is pended here. */
            NVIC_ISPR0 = NVIC_BIT_UART0_TX;
        }
    }
}

void UART0_TX_Handler(void)
{
    uint32_t tail = s_tail;
    const uint32_t head = s_head;

    /* Cleared before the bytes are written: the line of a byte sent after this raises it
     * again, so no completion is lost (QEMU sends at once and raises it once more for nothing,
     * which finds the ring empty). */
    UART_INTSTATUS(UART0_BASE) = UART_INTSTATUS_TX;

    while ((tail != head) && ((UART_STATE(UART0_BASE) & UART_STATE_TXFULL) == 0U) && !s_panic) {
        UART_DATA(UART0_BASE) = (uint32_t)s_ring[tail & RING_MASK];
        tail++;
        s_tail = tail;
    }
}

void cm3_log_start_ring(log_level_t level)
{
    cm3_uart_start(UART0_BASE);
    UART_CTRL(UART0_BASE) = UART_CTRL(UART0_BASE) | UART_CTRL_TX_INTEN;
    NVIC_IPR(UART0_TX_IRQ) = (uint8_t)CM3_PRIO_UART;
    NVIC_ICPR0 = NVIC_BIT_UART0_TX;
    NVIC_ISER0 = NVIC_BIT_UART0_TX;
    s_live = RING_LIVE;
    log_init(ring_sink, plat_time_ns, level);
}

void cm3_log_panic(void)
{
    if (!s_panic) {
        s_panic = true;
        flush_polled();
    }
}

/* The fatal paths' flush (cm3_reset.h), in place of cm3_startup.c's empty one. A fault or the
 * NMI may come before the reset handler has zeroed .bss, when these variables hold what an
 * earlier start (of this image, or of another program in the same RAM) left. So the flush runs
 * only if they look like a ring that was set up and is in order, and even stale ones can only
 * make it send at most CM3_LOG_RING_BYTES bytes of the ring's own array (the index is masked):
 * it never reads outside this file's variables and always ends. A ring not yet started (s_live
 * zeroed with .bss) or a flush already done (s_panic) sends nothing. */
void cm3_fatal_flush(void)
{
    if ((s_live == RING_LIVE) && ((s_head - s_tail) <= CM3_LOG_RING_BYTES)) {
        cm3_log_panic();
    }
}

void cm3_log_stats(cm3_log_stats_t *out)
{
    const uint32_t primask = cm3_irq_save();

    *out = s_stats;
    cm3_irq_restore(primask);
}
