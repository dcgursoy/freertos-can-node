/* SPDX-License-Identifier: MIT */
/*
 * The CAN stand-in of the Cortex-M3 build and its UART1 mirror (cm3_can.h).
 *
 * WHO TOUCHES WHAT. The mailboxes, the outstanding count and the abort mark are shared by the
 * driver's task (plat_can_tx(), plat_can_event(), plat_can_abort_tx()) and IRQ 31. The task
 * side changes them in a critical section, which holds off IRQ 31 (CM3_PRIO_CAN is below
 * configMAX_SYSCALL_INTERRUPT_PRIORITY), and IRQ 31 cannot be interrupted by the task, so the
 * handler needs no lock of its own. The event FIFO is lib/ring's SPSC ring: IRQ 31 pushes, the
 * driver's task pops. The byte ring toward UART1 has one producer priority and one consumer,
 * UART1's transmit interrupt (lower priority, so it never interrupts a producer): IRQ 31 (its
 * frames) and timer 1's interrupt (the repeated ONLINE) are both at CM3_PRIO_CAN, and handlers of
 * one priority never interrupt each other; cm3_can_start() writes the epoch's first bytes before
 * it enables either. The producer writes the bytes and then the head count, the consumer reads
 * the head count and then the bytes, each a volatile access, and each count is one 32-bit word,
 * read and written whole. At a reset cm3_can_flush_bounded() takes the consumer's place, with
 * every interrupt masked, so that neither side runs meanwhile. The link's decoder and the epoch
 * gate belong to UART1's receive interrupt; timer 1's interrupt reads whether the gate is open,
 * at the same priority. The receive FIFO is another of lib/ring's SPSC rings: UART1's receive
 * interrupt pushes, the driver's receive task pops (plat_can_rx(), one task by plat_can.h's
 * rule). The counts are written by those three interrupts (all at CM3_PRIO_CAN, so none
 * interrupts another) and the task side inside its critical section, which holds them all off.
 */
#include "cm3_can.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "task.h"

#include "can/can_frame.h"
#include "cm3_cpu.h"
#include "cm3_link.h"
#include "cm3_regs.h"
#include "cm3_retained.h"
#include "cm3_time.h"
#include "cm3_uart.h"
#include "platform.h"
#include "ring/spsc_ring.h"

#define MIRROR_MASK (CM3_CAN_MIRROR_RING_BYTES - 1U)

/* Timer 1's counts between two ONLINEs: it counts at CM3_CLOCK_HZ. */
#define ONLINE_REPEAT_COUNTS ((CM3_CLOCK_HZ / 1000U) * CM3_CAN_ONLINE_REPEAT_MS)

_Static_assert((CM3_CAN_MIRROR_RING_BYTES & MIRROR_MASK) == 0U,
               "the mirror's ring size is a power of two");
_Static_assert(PLAT_CAN_EVENT_FIFO_DEPTH >= PLAT_CAN_TX_MAILBOXES,
               "every outstanding frame's event fits into the FIFO");
_Static_assert((CM3_CAN_MIRROR_PACKET == 18U) && (CM3_CAN_MIRROR_WIRE == 20U),
               "THE MIRROR's packet is 18 bytes, 20 on the wire, as cm3_can.h says");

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

/* The frames received: UART1's receive interrupt pushes, the driver's receive task pops. */
static plat_can_rx_t s_rx_storage[PLAT_CAN_RX_FIFO_DEPTH];
static spsc_ring_t s_rx;

static volatile uint8_t s_mirror[CM3_CAN_MIRROR_RING_BYTES];
/* The head: the producers' (WHO TOUCHES WHAT: IRQ 31 and timer 1, cm3_can_start() before both). */
static volatile uint32_t s_mirror_head;
static volatile uint32_t s_mirror_tail; /* UART1's drain's */

static cm3_can_stats_t s_stats;

static cm3_link_decoder_t s_link_rx; /* UART1's receive interrupt's */
static cm3_link_gate_t s_gate;       /* UART1's receive interrupt's; timer 1's reads `open` */

/* --------------------------------------------------------------------------------- the mirror */

/* A producer of the ring (WHO TOUCHES WHAT): `length` bytes into it, whole or not at all. A
 * packet that does not fit is dropped and counted. */
static void wire_out(const uint8_t *bytes, uint32_t length)
{
    const uint32_t head = s_mirror_head;

    if (length <= (CM3_CAN_MIRROR_RING_BYTES - (head - s_mirror_tail))) {
        for (uint32_t i = 0U; i < length; i++) {
            s_mirror[(head + i) & MIRROR_MASK] = bytes[i];
        }
        s_mirror_head = head + length;
        /* Started here: UART1 raises its interrupt only after a byte has been sent. */
        NVIC_ISPR0 = NVIC_BIT_UART1_TX;
    } else {
        s_stats.mirror_dropped++;
    }
}

/* IRQ 31 only: one frame into the mirror's ring. */
static void mirror(const can_frame_t *frame)
{
    uint8_t layout[CM3_LINK_LAYOUT_BYTES];
    uint8_t wire[CM3_LINK_WIRE_MAX];
    uint32_t length;

    cm3_link_frame_to_layout(frame, layout);
    length = cm3_link_encode(CM3_CAN_MIRROR_TX, layout, CM3_LINK_LAYOUT_BYTES, wire);
    wire_out(wire, length);
}

/* ---------------------------------------------------------------------------------- the epoch */

/* This start's ONLINE into the ring (cm3_can.h, THE EPOCH). */
static void send_online(void)
{
    uint8_t payload[CM3_LINK_ONLINE_BYTES];
    uint8_t wire[CM3_LINK_WIRE_MAX];
    const uint32_t mirror_dropped = s_stats.mirror_dropped;

    cm3_link_put_u32(payload, s_gate.nonce);
    payload[4] = (uint8_t)CM3_LINK_VERSION;
    wire_out(wire, cm3_link_encode(CM3_LINK_ONLINE, payload, CM3_LINK_ONLINE_BYTES, wire));
    if (s_stats.mirror_dropped == mirror_dropped) {
        s_stats.link_onlines++;
    }
}

/* Timer 1 fires once, `counts` counts from now: RELOAD and VALUE both, so that the count starts
 * there whatever the timer held; the interrupt stops it (TIMER1_Handler), which makes it a
 * one-shot. rtos_selftest.c runs the same sequence in QEMU. */
static void timer1_arm(uint32_t counts)
{
    TIMER1_CTRL = 0U;
    TIMER1_INTSTATUS = 1U;
    TIMER1_RELOAD = counts;
    TIMER1_VALUE = counts;
    TIMER1_CTRL = TIMER_CTRL_ENABLE | TIMER_CTRL_IRQEN;
}

void TIMER1_Handler(void)
{
    /* Stopped and cleared first: the timer would otherwise reload and fire again in 200 ms
     * whatever this handler decides, and INTSTATUS holds the line (QEMU's cmsdk-apb-timer). */
    TIMER1_CTRL = 0U;
    TIMER1_INTSTATUS = 1U;

    /* The gate opens in UART1's receive interrupt, which also stops the timer and clears its
     * pending interrupt; the check keeps a stray entry from sending one ONLINE too many. */
    if (!s_gate.open) {
        send_online();
        timer1_arm(ONLINE_REPEAT_COUNTS);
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

void cm3_can_flush_bounded(void)
{
    /* A bound on the time, not on the polls: the watchdog it must stay inside counts time, and
     * what one poll of QEMU's UART costs depends on the host. The time is read only while UART1
     * has no room, which it always has while the host's end reads. cm3_time_counts() counts a
     * wrap that waits behind the mask (cm3_time.h), so the deadline holds here too. */
    const uint64_t deadline =
        cm3_time_counts() + (((uint64_t)CM3_CLOCK_HZ / 1000U) * CM3_CAN_FLUSH_BOUND_MS);
    const uint32_t head = s_mirror_head;
    uint32_t tail = s_mirror_tail;
    bool room = true;

    /* If a fault or an assertion interrupted the transmit interrupt between its write of DATA
     * and that of the tail, this sends that one byte again: one bad block at the reset, which a
     * reader of the stream counts and skips. */
    while (room && (tail != head)) {
        room = (UART_STATE(UART1_BASE) & UART_STATE_TXFULL) == 0U;
        while (!room && (cm3_time_counts() < deadline)) {
            room = (UART_STATE(UART1_BASE) & UART_STATE_TXFULL) == 0U;
        }
        if (room) {
            UART_DATA(UART1_BASE) = (uint32_t)s_mirror[tail & MIRROR_MASK];
            tail++;
            s_stats.wire_tx_drained_at_reset++;
        }
    }

    s_mirror_tail = tail;
    s_stats.wire_tx_cut_at_reset += head - tail;
}

/* --------------------------------------------------------------------- the link's receive side */

/* A FRAME_IN the gate delivered, straight into the receive FIFO, as if a bus had carried it
 * (cm3_can.h, THE LINK'S RECEIVE SIDE). Temporary: once lib/can's controller model runs here, a
 * FRAME_IN goes to the model's wire and the model delivers the frame. True if it went in. */
static bool receive(const cm3_link_packet_t *packet)
{
    plat_can_rx_t received = {.eof_ns = 0U};
    bool delivered = false;

    if (!cm3_link_layout_to_frame(packet->payload, &received.frame)) {
        /* No frame of the bus: what can_udp_decode() refuses on the host. */
        s_stats.link_bad++;
    } else {
        s_stats.link_rx_packets++;
        received.eof_ns = plat_time_ns();
        if (spsc_ring_push(&s_rx, &received)) {
            s_stats.rx_delivered++;
            delivered = true;
        } else {
            s_stats.rx_fifo_overruns++;
        }
    }

    return delivered;
}

void UART1_RX_Handler(void)
{
    cm3_link_packet_t packet;
    bool received = false;

    /* THE ORDER IS A RULE: clear INTSTATUS.RX first, then read DATA while STATE.RXFULL. QEMU's
     * model (cm3_regs.h, The interrupts) offers its next byte only once DATA has been read.
     * Cleared after the loop, a byte that comes between the last read of STATE and the clear sits
     * in DATA with its flag wiped and the link dies (a design-stage probe: 0 of 50 acked). */
#ifndef FCN_CM3_FAULT_RX_CLEAR_LATE /* a test variant's fault (tests/cm3/CMakeLists.txt) */
    UART_INTSTATUS(UART1_BASE) = UART_INTSTATUS_RX;
#endif
    while ((UART_STATE(UART1_BASE) & UART_STATE_RXFULL) != 0U) {
        const uint8_t byte = (uint8_t)UART_DATA(UART1_BASE);
        const cm3_link_result_t result = cm3_link_decoder_push(&s_link_rx, byte, &packet);
        const cm3_link_verdict_t verdict = cm3_link_gate_admit(&s_gate, result, &packet);

        if (verdict == CM3_LINK_GATE_DELIVER) {
            if (packet.type == CM3_LINK_FRAME_IN) {
                if (receive(&packet)) {
                    received = true;
                }
            } else {
                /* A SIM: counted only, until the controller has a fault to set. */
                s_stats.link_rx_packets++;
            }
        } else if (verdict == CM3_LINK_GATE_BAD) {
            s_stats.link_bad++;
        } else if (verdict == CM3_LINK_GATE_STALE) {
            s_stats.rx_before_sync++;
        } else if (verdict == CM3_LINK_GATE_OPENED) {
            /* No more ONLINE: the timer stopped, and an expiry already pending dropped. */
            TIMER1_CTRL = 0U;
            TIMER1_INTSTATUS = 1U;
            NVIC_ICPR0 = NVIC_BIT_TIMER1;
            s_stats.link_synced++;
        } else {
            /* a byte inside a block, an empty block, or a SYNC once open: nothing to count */
        }
    }
#ifdef FCN_CM3_FAULT_RX_CLEAR_LATE /* the rule broken: tests/target/test_link_clear_order_cm3.py */
    UART_INTSTATUS(UART1_BASE) = UART_INTSTATUS_RX;
#endif

    /* One call for all the frames of this entry, as a controller raises its receive interrupt
     * once for a FIFO that is not empty. Before app_start() installs the ISR the frames wait in
     * the FIFO, and the receive task finds them on its first wake-up. */
    if (received && (s_isr != NULL)) {
        BaseType_t woken = pdFALSE;

        s_isr(s_isr_context, PLAT_CAN_IRQ_RX, &woken);
        /* Counted, because the receive task also wakes on its own timeout and finds the frames
         * then: without this call only the latency would show it. */
        s_stats.rx_irqs++;
        /* As in IRQ31_Handler: portYIELD_FROM_ISR() without its unsuffixed literal. */
        if (woken != pdFALSE) {
            SCB_ICSR = ICSR_PENDSVSET;
        }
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
    return spsc_ring_pop(&s_rx, out);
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
    /* One word, written only by UART1's receive interrupt: read whole. */
    out->rx_fifo_overruns = s_stats.rx_fifo_overruns;
}

/* -------------------------------------------------------------------------------- start, counts */

void cm3_can_start(void)
{
    static const uint8_t DELIMITER = 0U;
    /* Names this start: the reset count tells two starts of one power-on apart, the time two
     * power-ons (THE EPOCH). */
    const uint32_t nonce = cm3_retained_info()->resets ^ (uint32_t)plat_time_ns();

    (void)spsc_ring_init(&s_events, s_event_storage, (uint32_t)sizeof(plat_can_event_t),
                         PLAT_CAN_EVENT_FIFO_DEPTH);
    (void)spsc_ring_init(&s_rx, s_rx_storage, (uint32_t)sizeof(plat_can_rx_t),
                         PLAT_CAN_RX_FIFO_DEPTH);
    /* The decoder and the gate before the interrupt that feeds them: bytes may be waiting the
     * moment the receiver is on (a socket keeps what the host wrote). */
    cm3_link_decoder_init(&s_link_rx);
    cm3_link_gate_init(&s_gate, nonce);

    /* The ring's consumer first: it runs below every producer. */
    cm3_uart_start(UART1_BASE);
    UART_CTRL(UART1_BASE) = UART_CTRL(UART1_BASE) | UART_CTRL_TX_INTEN;
    NVIC_IPR(UART1_TX_IRQ) = (uint8_t)CM3_PRIO_UART;
    NVIC_ICPR0 = NVIC_BIT_UART1_TX;
    NVIC_ISER0 = NVIC_BIT_UART1_TX;

    /* THE START-UP RULE: the lone delimiter and the first ONLINE go into the ring before any
     * source at CM3_PRIO_CAN is enabled. This runs in main(), before the scheduler, where no
     * critical section masks those sources: enabled earlier, IRQ 31 or timer 1 could write to
     * the ring while this function does, and the ring takes one producer priority at a time
     * (WHO TOUCHES WHAT). */
    wire_out(&DELIMITER, 1U);
    send_online();

    NVIC_IPR(CM3_SOFT_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_SOFT;
    NVIC_ISER0 = NVIC_BIT_SOFT;

    NVIC_IPR(TIMER1_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_TIMER1;
    NVIC_ISER0 = NVIC_BIT_TIMER1;
    timer1_arm(ONLINE_REPEAT_COUNTS);

    cm3_uart_enable_rx(UART1_BASE);
    NVIC_IPR(UART1_RX_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_UART1_RX;
    NVIC_ISER0 = NVIC_BIT_UART1_RX;
}

void cm3_can_stats(cm3_can_stats_t *out)
{
    const uint32_t primask = cm3_irq_save();

    *out = s_stats;
    cm3_irq_restore(primask);
}
