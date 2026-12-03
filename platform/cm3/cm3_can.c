/* SPDX-License-Identifier: MIT */
/*
 * The CAN stand-in of the Cortex-M3 build and its UART1 mirror (cm3_can.h).
 *
 * WHO TOUCHES WHAT. The mailboxes, the outstanding count and the abort mark are shared by the
 * driver's task (plat_can_tx(), plat_can_event(), plat_can_abort_tx()) and IRQ 31. The task
 * side changes them in a critical section, which holds off IRQ 31 (CM3_PRIO_CAN is below
 * configMAX_SYSCALL_INTERRUPT_PRIORITY), and IRQ 31 cannot be interrupted by the task, so the
 * handler needs no lock of its own. The event FIFO is lib/ring's SPSC ring: IRQ 31 pushes, the
 * driver's task pops. The mirror's byte ring has one producer, IRQ 31, and one consumer, UART1's
 * transmit interrupt (lower priority, so it never interrupts the producer): the producer writes
 * the bytes and then the head count, the consumer reads the head count and then the bytes, each
 * a volatile access, and each count is one 32-bit word, read and written whole.
 */
#include "cm3_can.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "task.h"

#include "can/can_frame.h"
#include "cm3_cpu.h"
#include "cm3_regs.h"
#include "cm3_uart.h"
#include "crc/crc.h"
#include "platform.h"
#include "ring/spsc_ring.h"

#define MIRROR_MASK (CM3_CAN_MIRROR_RING_BYTES - 1U)

_Static_assert((CM3_CAN_MIRROR_RING_BYTES & MIRROR_MASK) == 0U,
               "the mirror's ring size is a power of two");
_Static_assert(PLAT_CAN_EVENT_FIFO_DEPTH >= PLAT_CAN_TX_MAILBOXES,
               "every outstanding frame's event fits into the FIFO");

/* The 16-byte layout of can_backend.h. */
#define LAYOUT_BYTES  16U
#define LAYOUT_EXT    0x80000000U
#define LAYOUT_RTR    0x40000000U
#define LAYOUT_LENGTH 4U
#define LAYOUT_DATA   8U

typedef struct {
    can_frame_t frame;
    uint32_t handle;
    uint32_t serial; /* load order */
    uint64_t submit_ns;
    bool loaded;
} mailbox_t;

static mailbox_t s_mailboxes[PLAT_CAN_TX_MAILBOXES];
static uint32_t s_outstanding; /* accepted frames whose event the driver has not taken */
static uint32_t s_next_serial;
static uint32_t s_abort_mark; /* the serial of the first frame loaded after the abort */
static bool s_abort_pending;  /* an abort IRQ 31 has not served yet */

static plat_can_event_t s_event_storage[PLAT_CAN_EVENT_FIFO_DEPTH];
static spsc_ring_t s_events;

static plat_can_isr_t s_isr;
static void *s_isr_context;

static volatile uint8_t s_mirror[CM3_CAN_MIRROR_RING_BYTES];
static volatile uint32_t s_mirror_head; /* IRQ 31's */
static volatile uint32_t s_mirror_tail; /* UART1's drain's */

static cm3_can_stats_t s_stats;

/* --------------------------------------------------------------------------------- the mirror */

static void put_u32le(uint8_t *out, uint32_t value)
{
    out[0] = (uint8_t)(value & 0xFFU);
    out[1] = (uint8_t)((value >> 8U) & 0xFFU);
    out[2] = (uint8_t)((value >> 16U) & 0xFFU);
    out[3] = (uint8_t)((value >> 24U) & 0xFFU);
}

/* The packet of cm3_can.h, THE MIRROR, before encoding. */
static void make_packet(const can_frame_t *frame, uint8_t packet[CM3_CAN_MIRROR_PACKET])
{
    uint8_t *const layout = &packet[1];
    uint32_t can_id = frame->id;

    if ((frame->flags & CAN_FLAG_EXT) != 0U) {
        can_id |= LAYOUT_EXT;
    }
    if ((frame->flags & CAN_FLAG_RTR) != 0U) {
        can_id |= LAYOUT_RTR;
    }

    packet[0] = (uint8_t)CM3_CAN_MIRROR_TX;
    for (uint32_t i = 0U; i < LAYOUT_BYTES; i++) {
        layout[i] = 0U;
    }
    put_u32le(layout, can_id);
    layout[LAYOUT_LENGTH] = frame->dlc;
    if ((frame->flags & CAN_FLAG_RTR) == 0U) {
        for (uint32_t i = 0U; i < (uint32_t)frame->dlc; i++) {
            layout[LAYOUT_DATA + i] = frame->data[i];
        }
    }
    packet[CM3_CAN_MIRROR_PACKET - 1U] =
        (uint8_t)(crc8_j1850_update(CRC8_J1850_INIT, packet, CM3_CAN_MIRROR_PACKET - 1U) ^
                  CRC8_J1850_XOROUT);
}

/* COBS: each run of non-zero bytes is preceded by its length plus one, and a zero byte ends the
 * packet. A packet of 18 bytes has no run of 254, so one code byte per zero byte of the packet
 * and one more: CM3_CAN_MIRROR_WIRE bytes with the delimiter. Returns the bytes written. */
static uint32_t cobs_encode(const uint8_t packet[CM3_CAN_MIRROR_PACKET],
                            uint8_t wire[CM3_CAN_MIRROR_WIRE])
{
    uint32_t code_at = 0U;
    uint32_t out = 1U;
    uint8_t code = 1U;

    for (uint32_t i = 0U; i < CM3_CAN_MIRROR_PACKET; i++) {
        if (packet[i] == 0U) {
            wire[code_at] = code;
            code_at = out;
            out++;
            code = 1U;
        } else {
            wire[out] = packet[i];
            out++;
            code++;
        }
    }
    wire[code_at] = code;
    wire[out] = 0U;
    out++;

    return out;
}

/* IRQ 31 only: one frame into the mirror's ring, whole or not at all. */
static void mirror(const can_frame_t *frame)
{
    uint8_t packet[CM3_CAN_MIRROR_PACKET];
    uint8_t wire[CM3_CAN_MIRROR_WIRE];
    const uint32_t head = s_mirror_head;
    uint32_t length;

    make_packet(frame, packet);
    length = cobs_encode(packet, wire);

    if (length <= (CM3_CAN_MIRROR_RING_BYTES - (head - s_mirror_tail))) {
        for (uint32_t i = 0U; i < length; i++) {
            s_mirror[(head + i) & MIRROR_MASK] = wire[i];
        }
        s_mirror_head = head + length;
        /* Started here: UART1 raises its interrupt only after a byte has been sent. */
        NVIC_ISPR0 = NVIC_BIT_UART1_TX;
    } else {
        s_stats.mirror_dropped++;
    }
}

void UART1_TX_Handler(void)
{
    uint32_t tail = s_mirror_tail;
    const uint32_t head = s_mirror_head;

    /* Cleared before the bytes are written, as UART0's drain does (cm3_log_ring.c). */
    UART_INTSTATUS(UART1_BASE) = UART_INTSTATUS_TX;

    while ((tail != head) && ((UART_STATE(UART1_BASE) & UART_STATE_TXFULL) == 0U)) {
        UART_DATA(UART1_BASE) = (uint32_t)s_mirror[tail & MIRROR_MASK];
        tail++;
        s_mirror_tail = tail;
    }
}

/* ------------------------------------------------------------------------------ the controller */

/* Serial `a` was given out before `b`: their difference, modulo 2^32, is "negative". Right while
 * the two are less than 2^31 loads apart, which mailboxes in use at the same time always are. */
static bool serial_before(uint32_t a, uint32_t b)
{
    return ((a - b) & 0x80000000U) != 0U;
}

/* The loaded mailbox that wins arbitration: the lowest key, then the earliest load (serials
 * compared as a difference, so that their wrap does no harm). PLAT_CAN_TX_MAILBOXES if none. */
static uint32_t next_on_bus(void)
{
    uint32_t best = PLAT_CAN_TX_MAILBOXES;
    uint32_t best_key = 0U;

    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        if (s_mailboxes[i].loaded) {
            const uint32_t key = can_frame_arbitration_key(&s_mailboxes[i].frame);
            bool wins = (best == PLAT_CAN_TX_MAILBOXES) || (key < best_key);

            if ((best != PLAT_CAN_TX_MAILBOXES) && (key == best_key)) {
                wins = serial_before(s_mailboxes[i].serial, s_mailboxes[best].serial);
            }
            if (wins) {
                best = i;
                best_key = key;
            }
        }
    }

    return best;
}

/* The frame in mailbox `index` leaves it: its one event. */
static void complete(uint32_t index, bool aborted)
{
    mailbox_t *const box = &s_mailboxes[index];
    plat_can_event_t event = {.kind = PLAT_CAN_EVENT_TX_DONE};
    const uint64_t now_ns = plat_time_ns();

    event.handle = box->handle;
    event.eof_ns = now_ns;

    if (aborted || !can_frame_is_valid(&box->frame)) {
        event.kind = PLAT_CAN_EVENT_TX_ABORTED;
        s_stats.tx_aborted++;
    } else {
        event.kind = PLAT_CAN_EVENT_TX_DONE;
        event.submit_ns = box->submit_ns;
        event.start_ns = now_ns;
        mirror(&box->frame);
        s_stats.tx_done++;
    }

    box->loaded = false;

    /* Never full: at most PLAT_CAN_TX_MAILBOXES events are outstanding. */
    const bool pushed = spsc_ring_push(&s_events, &event);

    configASSERT(pushed);
}

void IRQ31_Handler(void)
{
    const bool abort = s_abort_pending;
    const uint32_t mark = s_abort_mark;
    bool events = false;
    uint32_t index = next_on_bus();

    while (index < PLAT_CAN_TX_MAILBOXES) {
        /* An abort takes the frames loaded before it: those whose serial precedes the mark. */
        const bool aborted = abort && serial_before(s_mailboxes[index].serial, mark);

        complete(index, aborted);
        events = true;
        index = next_on_bus();
    }
    s_abort_pending = false;

    if (events && (s_isr != NULL)) {
        BaseType_t woken = pdFALSE;

        s_isr(s_isr_context, PLAT_CAN_IRQ_EVENT, &woken);
        /* What portYIELD_FROM_ISR() does (its register literal lacks a U suffix, MISRA rule
         * 7.2): pend PendSV, which switches tasks once no interrupt is active. */
        if (woken != pdFALSE) {
            SCB_ICSR = ICSR_PENDSVSET;
        }
    }
}

/* ------------------------------------------------------------------------ plat_can.h, task side */

void plat_can_set_isr(plat_can_isr_t isr, void *context)
{
    s_isr = isr;
    s_isr_context = context;
}

bool plat_can_tx(const can_frame_t *frame, uint32_t handle)
{
    const uint64_t now_ns = plat_time_ns();
    bool accepted = false;

    taskENTER_CRITICAL();

    if (s_outstanding < PLAT_CAN_TX_MAILBOXES) {
        /* Fewer frames outstanding than mailboxes, so one is free. */
        for (uint32_t i = 0U; (i < PLAT_CAN_TX_MAILBOXES) && !accepted; i++) {
            if (!s_mailboxes[i].loaded) {
                s_mailboxes[i].frame = *frame;
                s_mailboxes[i].handle = handle;
                s_mailboxes[i].serial = s_next_serial;
                s_mailboxes[i].submit_ns = now_ns;
                s_mailboxes[i].loaded = true;
                s_next_serial++;
                s_outstanding++;
                accepted = true;
            }
        }
    } else {
        s_stats.tx_refused++;
    }

    taskEXIT_CRITICAL();

    if (accepted) {
        NVIC_ISPR0 = NVIC_BIT_SOFT;
    }

    return accepted;
}

bool plat_can_rx(plat_can_rx_t *out)
{
    (void)out;
    return false;
}

bool plat_can_event(plat_can_event_t *out)
{
    const bool taken = spsc_ring_pop(&s_events, out);

    if (taken &&
        ((out->kind == PLAT_CAN_EVENT_TX_DONE) || (out->kind == PLAT_CAN_EVENT_TX_ABORTED))) {
        taskENTER_CRITICAL();
        s_outstanding--;
        taskEXIT_CRITICAL();
    }

    return taken;
}

void plat_can_abort_tx(void)
{
    taskENTER_CRITICAL();
    s_abort_mark = s_next_serial;
    s_abort_pending = true;
    taskEXIT_CRITICAL();
    NVIC_ISPR0 = NVIC_BIT_SOFT;
}

void plat_can_request_restart(void)
{
    /* Never bus off: nothing to recover from. */
}

void plat_can_get_status(plat_can_status_t *out)
{
    out->state = (uint8_t)PLAT_CAN_ERROR_ACTIVE;
    out->tec = 0U;
    out->rec = 0U;
    out->rx_fifo_overruns = 0U;
}

/* -------------------------------------------------------------------------------- start, counts */

void cm3_can_start(void)
{
    (void)spsc_ring_init(&s_events, s_event_storage, (uint32_t)sizeof(plat_can_event_t),
                         PLAT_CAN_EVENT_FIFO_DEPTH);

    cm3_uart_start(UART1_BASE);
    UART_CTRL(UART1_BASE) = UART_CTRL(UART1_BASE) | UART_CTRL_TX_INTEN;
    NVIC_IPR(UART1_TX_IRQ) = (uint8_t)CM3_PRIO_UART;
    NVIC_ICPR0 = NVIC_BIT_UART1_TX;
    NVIC_ISER0 = NVIC_BIT_UART1_TX;

    NVIC_IPR(CM3_SOFT_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_SOFT;
    NVIC_ISER0 = NVIC_BIT_SOFT;
}

void cm3_can_stats(cm3_can_stats_t *out)
{
    const uint32_t primask = cm3_irq_save();

    *out = s_stats;
    cm3_irq_restore(primask);
}
