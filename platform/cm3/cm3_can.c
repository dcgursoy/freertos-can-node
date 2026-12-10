/* SPDX-License-Identifier: MIT */
/*
 * The CAN controller of the Cortex-M3 build, lib/can's controller model, and its UART1 wire
 * (cm3_can.h).
 *
 * WHO TOUCHES WHAT. Every entry point of the model runs at one priority, CM3_PRIO_CAN: IRQ 31
 * (pended by the task side's requests and by cm3_can_sim()), TIMER1 (IRQ 9, the one-shot wake-up)
 * and UART1's receive interrupt (IRQ 2, which hands the model the frames of the link); each ends in
 * a pass, the receive interrupt when it handed in a frame or queued a SIM. Handlers of one priority
 * never preempt each other on a Cortex-M3, so the model (s_ctrl) is never re-entered and needs no
 * lock, and the times it is given, each read from plat_time_ns() when it is called, never go back.
 * The mailboxes, the outstanding count, the abort mark and the restart flag are shared by the
 * driver's task (plat_can_tx(), plat_can_event(), plat_can_abort_tx(), plat_can_request_restart())
 * and the pass. The task side changes them in a critical section, which holds off CM3_PRIO_CAN
 * (below configMAX_SYSCALL_INTERRUPT_PRIORITY), and then pends IRQ 31; the pass cannot be
 * interrupted by the task. The model never runs in task context, so no task stack carries it. The
 * status the pass publishes is read by plat_can_get_status() in a critical section. The event FIFO
 * is lib/ring's SPSC ring: the pass pushes, the driver's task pops. The byte ring toward UART1 has
 * one producer priority and one consumer, UART1's transmit interrupt (lower priority, so it never
 * interrupts a producer): the pass writes its frames, the repeated ONLINE and the SIM_DONEs, the
 * receive interrupt the SIM_DONE of a SIM it refused for want of room in the queue, and
 * cm3_can_start() writes the epoch's first bytes before it enables any source at CM3_PRIO_CAN. The
 * producer writes the bytes and then the head count, the consumer reads the head count and then the
 * bytes, each a volatile access, and each count is one 32-bit word, read and written whole. At a
 * reset cm3_can_flush_bounded() takes the consumer's place, with every interrupt masked, so that
 * neither side runs meanwhile. The link's decoder and the epoch gate belong to UART1's receive
 * interrupt; the pass reads whether the gate is open, at the same priority, and the receive
 * interrupt takes the ONLINE's wake-up back when the gate opens. The receive FIFO is another of
 * lib/ring's SPSC rings: the pass pushes the frames the model delivers, the driver's receive task
 * pops (plat_can_rx(), one task by plat_can.h's rule). The counts are written by the pass, UART1's
 * receive interrupt (both at CM3_PRIO_CAN, so neither interrupts the other) and the task side
 * inside its critical section, which holds both off. The simulation's queue is filled the same way,
 * by the receive interrupt and by cm3_can_sim() inside its critical section, and emptied by the
 * pass.
 */
#include "cm3_can.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "task.h"

#include "can/can_ctrl.h"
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

_Static_assert((CM3_CAN_MIRROR_RING_BYTES & MIRROR_MASK) == 0U,
               "the mirror's ring size is a power of two");
_Static_assert(PLAT_CAN_EVENT_FIFO_DEPTH >= (2U * PLAT_CAN_TX_MAILBOXES),
               "every outstanding frame's event fits into the FIFO beside the state events");
_Static_assert((CM3_CAN_MIRROR_PACKET == 18U) && (CM3_CAN_MIRROR_WIRE == 20U),
               "THE MIRROR's packet is 18 bytes, 20 on the wire, as cm3_can.h says");
/* The driver's interface numbers the error states as the fault confinement does, and has as many
 * mailboxes as the model: both pass through without translation. */
_Static_assert((int)PLAT_CAN_ERROR_ACTIVE == (int)CAN_FC_ERROR_ACTIVE, "state numbering");
_Static_assert((int)PLAT_CAN_ERROR_PASSIVE == (int)CAN_FC_ERROR_PASSIVE, "state numbering");
_Static_assert((int)PLAT_CAN_BUS_OFF == (int)CAN_FC_BUS_OFF, "state numbering");
_Static_assert(PLAT_CAN_TX_MAILBOXES == CAN_CTRL_TX_MAILBOXES, "mailbox count");

/* State events fill the event FIFO only up to here; the rest is kept for the transmit outcomes,
 * as posix_can.c does. */
#define STATE_EVENT_LIMIT (PLAT_CAN_EVENT_FIFO_DEPTH - PLAT_CAN_TX_MAILBOXES)

/* The longest TIMER1 is armed for: posix_can.c's MAX_SLEEP_NS, which bounds how late a state
 * change that found the event FIFO full is told. 1,250,000 counts, well inside the 32 bits. */
#define MAX_WAKEUP_NS 50000000ULL
/* The shortest: 1 us, 25 counts. */
#define MIN_WAKEUP_COUNTS (1000U / CM3_TIME_NS_PER_COUNT)

/* The time between two ONLINEs (THE EPOCH), in the nanoseconds of plat_time_ns(). */
#define ONLINE_REPEAT_NS ((uint64_t)CM3_CAN_ONLINE_REPEAT_MS * 1000000ULL)

/* The users of TIMER1 (TIMER1, the one wake-up, below), each an index into s_wake_ns, and the
 * time a user states when it needs no pass (the model's own "none", so its next wake-up is
 * stated as it comes). */
#define WAKE_MODEL  0U
#define WAKE_ONLINE 1U
#define WAKE_USERS  2U
#define WAKE_NEVER  CAN_CTRL_NO_WAKEUP

/* A mailbox as the driver sees it: FREE until plat_can_tx() loads it, LOADED until a pass hands
 * it to the model (or aborts it), SUBMITTED until the model reports its outcome. The model's
 * handle of a frame is its mailbox's index; the driver's handle stays in the mailbox. */
typedef enum { BOX_FREE = 0, BOX_LOADED, BOX_SUBMITTED } box_state_t;

typedef struct {
    can_frame_t frame;
    uint32_t handle;
    uint32_t serial; /* load order */
    box_state_t state;
} mailbox_t;

/* The entry point a pass runs for. Only UART1's receive interrupt is told apart: the frames its
 * pass delivers are counted (link_rx_delivered), the one sign that this pass runs at all, since
 * the passes of the other entry points deliver the same frames too, only later. */
typedef enum { ENTRY_REQUEST = 0, ENTRY_TIMER, ENTRY_LINK_RX } entry_t;

static mailbox_t s_mailboxes[PLAT_CAN_TX_MAILBOXES];
static uint32_t s_outstanding; /* accepted frames whose event the driver has not taken */
static uint32_t s_next_serial;
static uint32_t s_abort_mark;  /* the serial of the first frame loaded after the abort */
static bool s_abort_pending;   /* an abort no pass has served yet */
static bool s_restart_pending; /* a restart no pass has served yet */

static can_ctrl_t s_ctrl;              /* the passes' */
static uint8_t s_told_state;           /* the passes': the state the driver was last sent */
static uint64_t s_wake_ns[WAKE_USERS]; /* the passes' (and the gate's opening): wake_at() */
static uint64_t s_armed_ns;            /* the passes' and TIMER1's: wake_arm() */
static plat_can_status_t s_status;     /* published by the pass */

static plat_can_event_t s_event_storage[PLAT_CAN_EVENT_FIFO_DEPTH];
static spsc_ring_t s_events;

static plat_can_isr_t s_isr;
static void *s_isr_context;

/* The frames received: the pass pushes what the model delivers, the driver's receive task pops. */
static plat_can_rx_t s_rx_storage[PLAT_CAN_RX_FIFO_DEPTH];
static spsc_ring_t s_rx;

static volatile uint8_t s_mirror[CM3_CAN_MIRROR_RING_BYTES];
/* The head: the producers' (WHO TOUCHES WHAT: the pass, the receive interrupt for a refused
 * SIM's SIM_DONE, cm3_can_start() before both). */
static volatile uint32_t s_mirror_head;
static volatile uint32_t s_mirror_tail; /* UART1's drain's */

static cm3_can_stats_t s_stats;

static cm3_link_decoder_t s_link_rx; /* UART1's receive interrupt's */
static cm3_link_gate_t s_gate;       /* UART1's receive interrupt's; the pass reads `open` */

/* A simulation command waiting for its pass (cm3_can.h, THE SIMULATION); `ok` is step 3's
 * verdict, which its SIM_DONE carries. */
typedef struct {
    uint32_t arg;
    uint8_t id;
    uint8_t op;
    bool ok;
} sim_t;

static sim_t s_sims[CM3_CAN_SIM_QUEUE]; /* WHO TOUCHES WHAT: the simulation's queue */
static uint32_t s_sim_count;
static uint8_t s_sim_local_id; /* cm3_can_sim()'s next id, inside its critical section */

static void pass(entry_t entry); /* below: every entry point at CM3_PRIO_CAN ends in one */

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

/* The pass only: one frame into the mirror's ring. */
static void mirror(const can_frame_t *frame)
{
    uint8_t layout[CM3_LINK_LAYOUT_BYTES];
    uint8_t wire[CM3_LINK_WIRE_MAX];
    uint32_t length;

    cm3_link_frame_to_layout(frame, layout);
    length = cm3_link_encode(CM3_CAN_MIRROR_TX, layout, CM3_LINK_LAYOUT_BYTES, wire);
    wire_out(wire, length);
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

/* -------------------------------------------------------------------- TIMER1, the one wake-up */

/* TIMER1 (IRQ 9, CM3_PRIO_CAN) is ONE one-shot, shared by everything here that has to run at a
 * time. Each user states the time it next needs a pass with wake_at(); wake_arm() sets the timer
 * for the earliest of them, never further than MAX_WAKEUP_NS ahead. TIMER1's interrupt ends in
 * a pass, and every pass leaves the timer armed, so a user whose time has come finds it in a pass
 * and must state its next one there, or WAKE_NEVER if it has none: a time left behind in its
 * slot stays due, and would have the timer fire every MIN_WAKEUP_COUNTS for good. A user joins
 * by taking the next WAKE_* index. There are two: the model, at can_ctrl_next_wakeup()
 * (WAKE_MODEL), and the link's repeated ONLINE until SYNC (WAKE_ONLINE, repeat_online()). */
static void wake_at(uint32_t user, uint64_t at_ns)
{
    s_wake_ns[user] = at_ns;
}

/* TIMER1 for the earliest wake-up, at most MAX_WAKEUP_NS after `now_ns`, the pass's time. The
 * register sequence is the one tests/cm3/rtos_selftest.c's timer1_start_every() runs in QEMU; the
 * handler disables the timer, which makes it a one-shot. A time already due (a user wants a pass
 * at once) is rounded up to MIN_WAKEUP_COUNTS.
 *
 * Left alone while it is armed for a time no later than that (s_armed_ns): the expiry it has
 * comes first, and its pass arms it again. So only a pass that needs an earlier wake-up, or the
 * pass after an expiry, which has nothing armed, writes the timer: not the passes that hand the
 * model a frame to queue behind the one on the wire, nor those with nothing new. The node sends
 * hundreds of frames a second, at two passes or more each. A wake-up that moved later (the frame
 * it was for was aborted) costs one pass that finds nothing due.
 *
 * The counts are from the pass's time, so a wake-up comes late by the pass's own run time. That
 * changes no outcome: the model is polled at whatever time the pass has, and the times it reports
 * are its bus's (can_ctrl.h, TIME). */
static void wake_arm(uint64_t now_ns)
{
    uint64_t at_ns = now_ns + MAX_WAKEUP_NS;
    uint64_t counts = MIN_WAKEUP_COUNTS;

    for (uint32_t i = 0U; i < WAKE_USERS; i++) {
        if (s_wake_ns[i] < at_ns) {
            at_ns = s_wake_ns[i];
        }
    }

    if (at_ns < s_armed_ns) {
        if (at_ns > now_ns) {
            counts = ((at_ns - now_ns) + (CM3_TIME_NS_PER_COUNT - 1U)) / CM3_TIME_NS_PER_COUNT;
            if (counts < MIN_WAKEUP_COUNTS) {
                counts = MIN_WAKEUP_COUNTS;
            }
        }

        TIMER1_CTRL = 0U;
        TIMER1_INTSTATUS = 1U;
        TIMER1_RELOAD = (uint32_t)counts;
        TIMER1_VALUE = (uint32_t)counts;
        TIMER1_CTRL = TIMER_CTRL_ENABLE | TIMER_CTRL_IRQEN;
        s_armed_ns = now_ns + (counts * CM3_TIME_NS_PER_COUNT);
    }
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

/* The pass's part of the epoch: the next ONLINE, if one is due and no SYNC has come (THE EPOCH),
 * and the time of the one after it. The receive interrupt already takes the ONLINE's wake-up
 * back when the gate opens; it is taken back here too, so that no path to an open gate can leave
 * a due time behind (TIMER1, the one wake-up). */
static void repeat_online(uint64_t now_ns)
{
    if (s_gate.open) {
        wake_at(WAKE_ONLINE, WAKE_NEVER);
    } else if (s_wake_ns[WAKE_ONLINE] <= now_ns) {
        send_online();
        wake_at(WAKE_ONLINE, now_ns + ONLINE_REPEAT_NS);
    } else {
        /* not due yet: its time stays */
    }
}

/* ----------------------------------------------------------------------------- the simulation */

/* The bus faults by their number in a SIM (cm3_link.h): can_bus_fault_t's order. */
static const can_bus_fault_t SIM_FAULTS[] = {CAN_BUS_FAULT_NONE, CAN_BUS_FAULT_SHORT,
                                             CAN_BUS_FAULT_STUCK_DOMINANT, CAN_BUS_FAULT_NO_ACK};

/* A command into the simulation's queue, for the next pass; false if it is full. At
 * CM3_PRIO_CAN, or in a critical section (WHO TOUCHES WHAT). */
static bool queue_sim(uint8_t id, uint8_t op, uint32_t arg)
{
    bool queued = false;

    if (s_sim_count < CM3_CAN_SIM_QUEUE) {
        s_sims[s_sim_count].id = id;
        s_sims[s_sim_count].op = op;
        s_sims[s_sim_count].arg = arg;
        s_sims[s_sim_count].ok = false;
        s_sim_count++;
        queued = true;
    }

    return queued;
}

/* The SIM_DONE of command `id`, `op` into the ring: `ok`, and the controller as it is now
 * (cm3_can.h, THE SIMULATION). At CM3_PRIO_CAN only: it reads the model. */
static void answer_sim(uint8_t id, uint8_t op, bool ok)
{
    const can_ctrl_stats_t *const stats = can_ctrl_stats(&s_ctrl);
    const uint32_t counts[CM3_LINK_SIM_DONE_COUNTS] = {(uint32_t)stats->tx_frames,
                                                       (uint32_t)stats->tx_attempts_failed,
                                                       (uint32_t)stats->tx_aborted,
                                                       (uint32_t)stats->rx_frames,
                                                       (uint32_t)stats->rx_errors,
                                                       (uint32_t)stats->rx_lost_fault,
                                                       (uint32_t)stats->wire_overruns,
                                                       (uint32_t)stats->bus_off_events,
                                                       (uint32_t)stats->late_resyncs,
                                                       s_stats.rx_fifo_overruns,
                                                       s_stats.link_bad,
                                                       s_stats.rx_before_sync};
    const uint16_t tec = can_ctrl_tec(&s_ctrl);
    const uint16_t rec = can_ctrl_rec(&s_ctrl);
    uint8_t payload[CM3_LINK_SIM_DONE_BYTES];
    uint8_t wire[CM3_LINK_WIRE_MAX];

    payload[0] = id;
    payload[1] = op;
    payload[2] = ok ? 1U : 0U;
    payload[3] = (uint8_t)can_ctrl_state(&s_ctrl);
    payload[4] = (uint8_t)can_ctrl_fault(&s_ctrl);
    payload[5] = 0U;
    payload[6] = (uint8_t)(tec & 0xFFU);
    payload[7] = (uint8_t)(tec >> 8U);
    payload[8] = (uint8_t)(rec & 0xFFU);
    payload[9] = (uint8_t)(rec >> 8U);
    for (uint32_t i = 0U; i < CM3_LINK_SIM_DONE_COUNTS; i++) {
        cm3_link_put_u32(&payload[10U + (4U * i)], counts[i]);
    }
    wire_out(wire, cm3_link_encode(CM3_LINK_SIM_DONE, payload, CM3_LINK_SIM_DONE_BYTES, wire));
}

/* One command carried out at `now_ns`, or refused: whether it was carried out. */
static bool apply_sim(const sim_t *sim, uint64_t now_ns)
{
    bool ok = true;

    if (sim->op == CM3_LINK_SIM_STATUS) {
        /* nothing to change: its SIM_DONE is the answer */
    } else if ((sim->op == CM3_LINK_SIM_FAULT) &&
               (sim->arg < (uint32_t)(sizeof(SIM_FAULTS) / sizeof(SIM_FAULTS[0])))) {
        can_ctrl_set_fault(&s_ctrl, SIM_FAULTS[sim->arg], now_ns);
    } else if ((sim->op == CM3_LINK_SIM_INJECT_TX) && (sim->arg > 0U)) {
        can_ctrl_inject_tx_errors(&s_ctrl, sim->arg);
    } else if ((sim->op == CM3_LINK_SIM_INJECT_RX) && (sim->arg > 0U)) {
        can_ctrl_inject_rx_errors(&s_ctrl, sim->arg);
    } else {
        ok = false;
    }

    return ok;
}

/* The pass's step 3: every queued command, in order, at the pass's time. */
static void serve_sims(uint64_t now_ns)
{
    for (uint32_t i = 0U; i < s_sim_count; i++) {
        s_sims[i].ok = apply_sim(&s_sims[i], now_ns);
        if (s_sims[i].ok) {
            s_stats.sim_applied++;
        } else {
            s_stats.sim_refused++;
        }
    }
}

/* After the pass's step 6: the SIM_DONEs of step 3's commands, which leave the queue. Nothing
 * can queue a command between the two steps: the pass runs at CM3_PRIO_CAN, and the task side's
 * critical sections cannot run inside it. */
static void answer_sims(void)
{
    for (uint32_t i = 0U; i < s_sim_count; i++) {
        answer_sim(s_sims[i].id, s_sims[i].op, s_sims[i].ok);
    }
    s_sim_count = 0U;
}

/* --------------------------------------------------------------------- the link's receive side */

/* A FRAME_IN the gate delivered, onto the model's wire at the time its packet ended, as
 * posix_can.c hands the model a frame its transport read (cm3_can.h, THE LINK'S RECEIVE SIDE).
 * The model delivers it at its end of frame on the modelled bus (RX_DELIVER, in a pass), or
 * counts it lost: wire_overruns, rx_lost_fault. True if it reached the model. */
static bool receive(const cm3_link_packet_t *packet)
{
    can_frame_t frame;
    bool handed_in = false;

    if (!cm3_link_layout_to_frame(packet->payload, &frame)) {
        /* No frame of the bus: what can_udp_decode() refuses on the host. */
        s_stats.link_bad++;
    } else {
        s_stats.link_rx_packets++;
        /* The model counts what it refuses; every frame of the layout is a valid CAN frame, so
         * a refusal is the bus's (a fault, the node bus off) or a full wire queue. */
        (void)can_ctrl_wire_rx(&s_ctrl, &frame, plat_time_ns());
        handed_in = true;
    }

    return handed_in;
}

/* A SIM the gate delivered into the simulation's queue for the pass, or, if it is full, refused
 * and answered at once (cm3_can.h, THE SIMULATION). True if it was queued. */
static bool receive_sim(const cm3_link_packet_t *packet)
{
    const uint8_t id = packet->payload[0];
    const uint8_t op = packet->payload[1];
    const bool queued = queue_sim(id, op, cm3_link_get_u32(&packet->payload[2]));

    s_stats.link_rx_packets++;
    if (!queued) {
        s_stats.sim_refused++;
        answer_sim(id, op, false);
    }

    return queued;
}

void UART1_RX_Handler(void)
{
    cm3_link_packet_t packet;
    bool pass_due = false; /* a frame handed to the model, or a SIM queued */

    /* THE ORDER IS A RULE: clear INTSTATUS.RX first, then read DATA while STATE.RXFULL. QEMU's
     * model (cm3_regs.h, The interrupts) offers its next byte only once DATA has been read.
     * Cleared after the loop, a byte that comes between the last read of STATE and the clear sits
     * in DATA with its flag wiped and the link dies (tests/target/test_link_clear_order_cm3.py). */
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
                    pass_due = true;
                }
            } else if (receive_sim(&packet)) {
                pass_due = true;
            } else {
                /* refused and answered: nothing for a pass to do */
            }
        } else if (verdict == CM3_LINK_GATE_BAD) {
            s_stats.link_bad++;
        } else if (verdict == CM3_LINK_GATE_STALE) {
            s_stats.rx_before_sync++;
        } else if (verdict == CM3_LINK_GATE_OPENED) {
            /* No more ONLINE: its wake-up taken back. The timer stays armed as it is (wake_arm()
             * only ever brings it earlier): the expiry it has runs a pass that finds the gate
             * open, sends nothing, and arms it for the model's wake-up alone. */
            wake_at(WAKE_ONLINE, WAKE_NEVER);
            s_stats.link_synced++;
        } else {
            /* a byte inside a block, an empty block, or a SYNC once open: nothing to count */
        }
    }
#ifdef FCN_CM3_FAULT_RX_CLEAR_LATE /* the rule broken: tests/target/test_link_clear_order_cm3.py */
    UART_INTSTATUS(UART1_BASE) = UART_INTSTATUS_RX;
#endif

    /* One pass for all the frames of this entry, as posix_can.c runs the model once after the
     * frames of one read of its transport. A frame that passed on a free bus ends at its
     * arrival and is delivered by this pass; one that waits for the bus, by the pass of
     * TIMER1's wake-up at its end of frame, which this pass arms. Without it a frame would wait
     * for the next pass of another entry point (a transmission, or TIMER1 armed for something
     * else, up to MAX_WAKEUP_NS away), and a burst could fill the wire queue meanwhile. The
     * frames this pass delivers are counted (link_rx_delivered): the other entry points deliver
     * them too, later, so only that count shows this pass. A queued SIM is carried out and
     * answered by this pass too, for the same reason: no other pass may come for 50 ms. */
    if (pass_due) {
        pass(ENTRY_LINK_RX);
    }
}

/* ------------------------------------------------------------------------------ the controller */

/* Serial `a` was given out before `b`: their difference, modulo 2^32, is "negative". Right while
 * the two are less than 2^31 loads apart, which mailboxes in use at the same time always are. */
static bool serial_before(uint32_t a, uint32_t b)
{
    return ((a - b) & 0x80000000U) != 0U;
}

/* The LOADED mailbox loaded first; PLAT_CAN_TX_MAILBOXES if none. */
static uint32_t oldest_loaded(void)
{
    uint32_t oldest = PLAT_CAN_TX_MAILBOXES;

    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        if ((s_mailboxes[i].state == BOX_LOADED) &&
            ((oldest == PLAT_CAN_TX_MAILBOXES) ||
             serial_before(s_mailboxes[i].serial, s_mailboxes[oldest].serial))) {
            oldest = i;
        }
    }

    return oldest;
}

/* An event into the FIFO; true if it found room. */
static bool push_event(const plat_can_event_t *event, uint32_t *causes)
{
    const bool pushed = spsc_ring_push(&s_events, event);

    if (pushed) {
        *causes |= PLAT_CAN_IRQ_EVENT;
    }

    return pushed;
}

/* The one outcome of the frame in mailbox `index`, which leaves it. Never refused: at most
 * PLAT_CAN_TX_MAILBOXES outcomes are outstanding, and state events stop at STATE_EVENT_LIMIT. */
static void complete(uint32_t index, const plat_can_event_t *event, uint32_t *causes)
{
    s_mailboxes[index].state = BOX_FREE;

    const bool pushed = push_event(event, causes);

    configASSERT(pushed);
}

static void abort_box(uint32_t index, uint64_t time_ns, uint32_t *causes)
{
    const plat_can_event_t event = {
        .kind = PLAT_CAN_EVENT_TX_ABORTED, .handle = s_mailboxes[index].handle, .eof_ns = time_ns};

    s_stats.tx_aborted++;
    complete(index, &event, causes);
}

/* posix_can.c's tell_state(): a state event unless `state` is what the driver was last sent,
 * and only while the FIFO holds fewer than STATE_EVENT_LIMIT events. The old state is the one
 * the driver was last sent, so the chain stays unbroken when changes in between were merged.
 * Returns whether the driver has been sent `state`. */
static bool tell_state(uint8_t state, uint16_t tec, uint16_t rec, uint64_t time_ns,
                       uint32_t *causes)
{
    bool told = (state == s_told_state);

    if (!told && (spsc_ring_count(&s_events) < STATE_EVENT_LIMIT)) {
        const plat_can_event_t event = {.kind = PLAT_CAN_EVENT_STATE,
                                        .eof_ns = time_ns,
                                        .state = state,
                                        .old_state = s_told_state,
                                        .tec = tec,
                                        .rec = rec};

        told = push_event(&event, causes);
        if (told) {
            s_told_state = state;
        }
    }

    return told;
}

/* The pass's steps 1 to 4 (THE PASS in cm3_can.h): the task side's requests, in posix_can.c's
 * order, and the simulation's commands. A pass runs whole between two critical sections of the
 * task side, so every frame the model already holds was loaded before a pending abort:
 * can_ctrl_tx_abort_all() takes them, and the abort mark is needed only for the mailboxes loaded
 * and not yet handed to the model. */
static void serve_driver(uint64_t now_ns, uint32_t *causes)
{
    uint32_t index;

    if (s_abort_pending) {
        uint32_t handles[CAN_CTRL_TX_MAILBOXES];
        const uint32_t removed = can_ctrl_tx_abort_all(&s_ctrl, handles, CAN_CTRL_TX_MAILBOXES);

        for (uint32_t i = 0U; i < removed; i++) {
            abort_box(handles[i], now_ns, causes);
        }
        /* Oldest first: the frames loaded before the mark all precede those loaded after it. */
        index = oldest_loaded();
        while ((index < PLAT_CAN_TX_MAILBOXES) &&
               serial_before(s_mailboxes[index].serial, s_abort_mark)) {
            abort_box(index, now_ns, causes);
            index = oldest_loaded();
        }
        s_abort_pending = false;
    }

    if (s_restart_pending) {
        can_ctrl_request_restart(&s_ctrl, now_ns);
        s_restart_pending = false;
    }

    serve_sims(now_ns);

    /* Into the model in load order, which is its order for equal arbitration keys. At the
     * pass's now, not at the load's time: the model's time never goes back (can_ctrl.h, TIME). */
    index = oldest_loaded();
    while (index < PLAT_CAN_TX_MAILBOXES) {
        if (can_ctrl_tx_submit(&s_ctrl, &s_mailboxes[index].frame, index, now_ns)) {
            s_mailboxes[index].state = BOX_SUBMITTED;
        } else {
            /* Not a valid CAN frame: the model has a mailbox for every one of the driver's. */
            abort_box(index, now_ns, causes);
        }
        index = oldest_loaded();
    }
}

/* The pass's step 5: every action due at `now_ns`, in a pass for `entry`. */
static void run_model(uint64_t now_ns, entry_t entry, uint32_t *causes)
{
    can_ctrl_action_t action;

    while (can_ctrl_poll(&s_ctrl, now_ns, &action)) {
        switch (action.kind) {
        case CAN_CTRL_ACTION_TX_COMPLETE: {
            const plat_can_event_t event = {.kind = PLAT_CAN_EVENT_TX_DONE,
                                            .handle = s_mailboxes[action.handle].handle,
                                            .submit_ns = action.submit_ns,
                                            .start_ns = action.start_ns,
                                            .eof_ns = action.time_ns};

            /* The frame has reached its end of frame on the modelled bus: now the wire. */
            mirror(&action.frame);
            s_stats.tx_done++;
            complete(action.handle, &event, causes);
            break;
        }

        case CAN_CTRL_ACTION_STATE_CHANGED:
            s_stats.state_changes++;
            if (!tell_state((uint8_t)action.state, action.tec, action.rec, action.time_ns,
                            causes)) {
                s_stats.state_events_merged++;
            }
            break;

        case CAN_CTRL_ACTION_TX_ABORTED:
            abort_box(action.handle, action.time_ns, causes);
            break;

        case CAN_CTRL_ACTION_RX_DELIVER: {
            /* A frame of the link's at its end of frame on the modelled bus, the time the
             * driver gets, as on the host (posix_can.c). */
            const plat_can_rx_t received = {.frame = action.frame, .eof_ns = action.time_ns};

            if (spsc_ring_push(&s_rx, &received)) {
                s_stats.rx_delivered++;
                if (entry == ENTRY_LINK_RX) {
                    s_stats.link_rx_delivered++;
                }
                *causes |= PLAT_CAN_IRQ_RX;
            } else {
                /* The driver did not drain its FIFO: a receive overrun, as on hardware. */
                s_stats.rx_fifo_overruns++;
            }
            break;
        }

        case CAN_CTRL_ACTION_NONE:
        default:
            break;
        }
    }

    /* A state change that found no room, in this pass or one before: the state now. */
    (void)tell_state((uint8_t)can_ctrl_state(&s_ctrl), can_ctrl_tec(&s_ctrl), can_ctrl_rec(&s_ctrl),
                     now_ns, causes);
}

/* The pass's step 6: the status for plat_can_get_status(), the receive FIFO's overruns among
 * it (the pass's own count, step 5), and the model's counts. */
static void publish(void)
{
    const can_ctrl_stats_t *const stats = can_ctrl_stats(&s_ctrl);

    s_status.state = (uint8_t)can_ctrl_state(&s_ctrl);
    s_status.tec = can_ctrl_tec(&s_ctrl);
    s_status.rec = can_ctrl_rec(&s_ctrl);
    s_status.rx_fifo_overruns = s_stats.rx_fifo_overruns;

    s_stats.model_tx_frames = (uint32_t)stats->tx_frames;
    s_stats.tx_attempts_failed = (uint32_t)stats->tx_attempts_failed;
    s_stats.late_resyncs = (uint32_t)stats->late_resyncs;
    s_stats.model_rx_frames = (uint32_t)stats->rx_frames;
    s_stats.wire_overruns = (uint32_t)stats->wire_overruns;
    s_stats.rx_lost_fault = (uint32_t)stats->rx_lost_fault;
    s_stats.bus_off_events = (uint32_t)stats->bus_off_events;
}

/* ------------------------------------------------------------------------------------ the pass */

/* One pass at plat_time_ns() (THE PASS in cm3_can.h): every entry point at CM3_PRIO_CAN ends in
 * one, UART1's receive interrupt when it handed the model a frame or queued a SIM; `entry` says
 * which. */
static void pass(entry_t entry)
{
    const uint64_t now_ns = plat_time_ns();
    uint32_t causes = 0U;

    s_stats.passes++;
    serve_driver(now_ns, &causes);
    run_model(now_ns, entry, &causes);
    publish();
    answer_sims();
    repeat_online(now_ns);
    wake_at(WAKE_MODEL, can_ctrl_next_wakeup(&s_ctrl));
    wake_arm(now_ns);

    if ((causes != 0U) && (s_isr != NULL)) {
        BaseType_t woken = pdFALSE;

        s_isr(s_isr_context, causes, &woken);
        /* Counted, because the receive task also wakes on its own timeout and finds the frames
         * then: without this cause only the latency would show it. */
        if ((causes & PLAT_CAN_IRQ_RX) != 0U) {
            s_stats.rx_irqs++;
        }
        /* What portYIELD_FROM_ISR() does (its register literal lacks a U suffix, MISRA rule
         * 7.2): pend PendSV, which switches tasks once no interrupt is active. */
        if (woken != pdFALSE) {
            SCB_ICSR = ICSR_PENDSVSET;
        }
    }
}

void IRQ31_Handler(void)
{
    pass(ENTRY_REQUEST);
}

void TIMER1_Handler(void)
{
    /* Stopped first, which makes it a one-shot; the pass arms it again. */
    TIMER1_CTRL = 0U;
    TIMER1_INTSTATUS = 1U;
    s_armed_ns = WAKE_NEVER;
    s_stats.timer_wakeups++;
    pass(ENTRY_TIMER);
}

/* ------------------------------------------------------------------------ plat_can.h, task side */

void plat_can_set_isr(plat_can_isr_t isr, void *context)
{
    s_isr = isr;
    s_isr_context = context;
}

bool plat_can_tx(const can_frame_t *frame, uint32_t handle)
{
    bool accepted = false;

    taskENTER_CRITICAL();

    if (s_outstanding < PLAT_CAN_TX_MAILBOXES) {
        /* Fewer frames outstanding than mailboxes, so one is free. */
        for (uint32_t i = 0U; (i < PLAT_CAN_TX_MAILBOXES) && !accepted; i++) {
            if (s_mailboxes[i].state == BOX_FREE) {
                s_mailboxes[i].frame = *frame;
                s_mailboxes[i].handle = handle;
                s_mailboxes[i].serial = s_next_serial;
                s_mailboxes[i].state = BOX_LOADED;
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
    taskENTER_CRITICAL();
    s_restart_pending = true;
    taskEXIT_CRITICAL();
    NVIC_ISPR0 = NVIC_BIT_SOFT;
}

void plat_can_get_status(plat_can_status_t *out)
{
    taskENTER_CRITICAL();
    *out = s_status;
    taskEXIT_CRITICAL();
}

/* -------------------------------------------------------------------------------- start, counts */

void cm3_can_start(void)
{
    static const uint8_t DELIMITER = 0U;
    const can_ctrl_config_t config = {.bitrate = CM3_CAN_BITRATE};
    /* Names this start: the reset count tells two starts of one power-on apart, the time two
     * power-ons (THE EPOCH). */
    const uint32_t nonce = cm3_retained_info()->resets ^ (uint32_t)plat_time_ns();

    /* Everything the handlers touch is set up before any CM3_PRIO_CAN source is enabled: main()
     * runs this before the scheduler, and an enabled source would preempt it at once. */
    (void)spsc_ring_init(&s_events, s_event_storage, (uint32_t)sizeof(plat_can_event_t),
                         PLAT_CAN_EVENT_FIFO_DEPTH);
    (void)spsc_ring_init(&s_rx, s_rx_storage, (uint32_t)sizeof(plat_can_rx_t),
                         PLAT_CAN_RX_FIFO_DEPTH);
    can_ctrl_init(&s_ctrl, &config, plat_time_ns());
    s_told_state = (uint8_t)PLAT_CAN_ERROR_ACTIVE;
    for (uint32_t i = 0U; i < WAKE_USERS; i++) {
        s_wake_ns[i] = WAKE_NEVER;
    }
    publish();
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
     * critical section masks those sources: enabled earlier, IRQ 31 or TIMER1 could write to
     * the ring while this function does, and the ring takes one producer priority at a time
     * (WHO TOUCHES WHAT). */
    wire_out(&DELIMITER, 1U);
    send_online();
    wake_at(WAKE_ONLINE, plat_time_ns() + ONLINE_REPEAT_NS);

    /* Armed for the next ONLINE (the model has nothing due before a request). */
    TIMER1_CTRL = 0U;
    TIMER1_INTSTATUS = 1U;
    NVIC_IPR(TIMER1_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_TIMER1;
    NVIC_ISER0 = NVIC_BIT_TIMER1;
    s_armed_ns = WAKE_NEVER;
    wake_arm(plat_time_ns());

    NVIC_IPR(CM3_SOFT_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_SOFT;
    NVIC_ISER0 = NVIC_BIT_SOFT;

    cm3_uart_enable_rx(UART1_BASE);
    NVIC_IPR(UART1_RX_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_UART1_RX;
    NVIC_ISER0 = NVIC_BIT_UART1_RX;
}

bool cm3_can_sim(uint8_t op, uint32_t arg)
{
    bool queued;

    taskENTER_CRITICAL();
    queued = queue_sim(s_sim_local_id, op, arg);
    if (queued) {
        s_sim_local_id = (uint8_t)(s_sim_local_id + 1U);
    }
    taskEXIT_CRITICAL();

    if (queued) {
        NVIC_ISPR0 = NVIC_BIT_SOFT;
    }

    return queued;
}

void cm3_can_stats(cm3_can_stats_t *out)
{
    const uint32_t primask = cm3_irq_save();

    *out = s_stats;
    cm3_irq_restore(primask);
}
