/* SPDX-License-Identifier: MIT */
/*
 * The CAN controller's own test on the Cortex-M3 (platform/cm3/cm3_can.c, lib/can's controller
 * model run in the guest's interrupts): the parts of its contract that the node never reaches.
 * The node's driver hands out at most one frame at a time in practice (plat_can_tx() pends
 * IRQ 31, which preempts the task at once), only valid frames, never more than 8, and asks for an
 * abort only on bus off or a stale mailbox, which a lone node the model acknowledges never shows.
 * So this program, not the node, loads several mailboxes inside one critical section (which
 * holds IRQ 31 and TIMER1 off, CM3_PRIO_CAN below configMAX_SYSCALL_INTERRUPT_PRIORITY), calls
 * the abort among them and while the model holds frames, fills every mailbox and hands over
 * invalid frames. A program at 0x0 (ld/boot.ld, loaded by QEMU with -kernel), run by
 * tests/target/test_can_cm3.py, which also reads UART1, the mirror.
 *
 * The model takes bus time: a frame is done only once its end of frame has passed on the
 * modelled bus at 500 kbit/s, on a later pass (most often TIMER1's). So every check WAITS for the
 * outcomes it expects (take_outcomes(): until that many TX_DONE or TX_ABORTED events have come,
 * then SETTLE_MS more for any extra event; WAIT_MS at most, of guest time) instead of taking them
 * at once. QEMU runs without -icount: the waits are bounds far above the frames' bus time, never
 * figures.
 *
 * It links the node's platform with the kernel and nothing of app/. A recording ISR stands in
 * for the driver's (plat_can_set_isr()); this task takes the events. Each check logs one line,
 * the events in the order the FIFO gave them as "<handle><D|A|S|?>" (TX_DONE, TX_ABORTED, STATE,
 * anything else), followed by " (waited out)" if its outcomes did not all come:
 *
 *  - ORDER. Seven frames loaded inside one critical section, in an order that is not the bus's:
 *    the model sends them by arbitration key, then load order, one event each.
 *    "can order: accepted <n>; <events>". Then the times each TX_DONE carries, against the bus
 *    the model keeps: submitted no earlier than the loads began and no later than the frame's
 *    start, on the bus for exactly its stuffed length at CM3_CAN_BITRATE, and started no earlier
 *    than the previous frame's end plus the intermission. "can order times: <k> of <n> agree".
 *  - REFUSE. Eight frames loaded inside one critical section; the ninth plat_can_tx() is
 *    refused. Once the model has sent all eight (the counts say so), their events are still
 *    untaken: a tenth call is refused as well. Once one event is taken, an eleventh is accepted.
 *    "can refuse: accepted <n> of 8, ninth <accepted|refused>, with 8 events untaken
 *    <accepted|refused>, after one taken <accepted|refused>" and "can refuse events: <events>".
 *  - ABORT. Inside one critical section three frames, then plat_can_abort_tx(), then two more:
 *    the three get TX_ABORTED (the mark: never handed to the model), the two TX_DONE in bus order.
 *    Then an abort with every mailbox empty, and a frame after it, which must be done: the abort
 *    does not stick. "can abort: <events>" and "can abort idle: <events>".
 *  - ABORT IN THE MODEL. Eight frames loaded together and handed to the model, then, at once,
 *    plat_can_abort_tx(), then a ninth frame: the frame on the wire completes, those still
 *    waiting in the model are aborted, the ninth is done. "can abort model: <events>".
 *  - INVALID. A frame with DLC 9 and a base-format frame with an identifier above 0x7FF are
 *    accepted and completed with TX_ABORTED (the model refuses them), and never mirrored; a valid
 *    one after them is done. "can invalid: <accepted|refused> x3; <events>".
 *  - TIMER. Two frames loaded together: the pass that hands them over finds nothing due, so the
 *    first completes on TIMER1's one-shot, and the second on the next one, armed by that pass.
 *    Right after the handover, the counts TIMER1 has left before it expires are read (0 if it
 *    has expired and its interrupt waits): while a frame is in the model, the next expiry can be
 *    no later than the end of the frame on the wire, a frame's bus time from the pass, whether
 *    that pass armed the timer or left an earlier expiry alone (cm3_can.c, wake_arm()). Armed
 *    at the 50 ms bound (1,250,000 counts) or at an ONLINE instead, it reads far more. A register
 *    value, not a time: the counts are the model's bus time, from the pass's own time.
 *    "can timer: <events>; wakeups <n>; expires in <counts> counts with <k> done" (TIMER1's
 *    one-shots during the check, the ONLINE repeats' among them, since the one-shot is shared;
 *    and how many of the two were done at the read, after which the reading says nothing). The
 *    reading is mostly taken before the first frame is done, and then says nothing of the arming
 *    for the second: a stall of the second (its wake-up never armed), which the 50 ms bound or an
 *    ONLINE would still end, is guarded at node level by test_node_cm3.py (no frame aborted, the
 *    frame rate).
 *  - EPOCH. UART1 is a file here, so no SYNC ever comes: cm3_can_start() has queued a lone
 *    delimiter and ONLINE, and the shared TIMER1 one-shot, which the pass after each expiry arms
 *    again, repeats ONLINE every CM3_CAN_ONLINE_REPEAT_MS. The task waits (bounded) for three
 *    ONLINEs: the start's and those of two one-shots in a row, so that the re-arming is shown to
 *    work, not only the first expiry. Nothing is received.
 *    "can epoch: onlines <n>, synced <n>, before sync <n>, bad <n>".
 *  - "can stats: done <n> aborted <n> refused <n> mirror dropped <n>; model tx <n> failed <n>;
 *    isr calls <n>".
 *  - FLUSH, once UART1 has had time to send the mirror. With UART1's transmit interrupt off at
 *    the NVIC, so that the ring keeps what the passes mirror, as under plat_reset()'s mask, 380
 *    frames are sent one at a time (each outcome waited for and taken), 7,600 bytes on the wire:
 *    more than the 2 KiB the ring held before, less than CM3_CAN_MIRROR_RING_BYTES with room for
 *    the ONLINE repeats meanwhile (65 of them, 13 s of guest time: each frame takes its bus time
 *    and a TIMER1 wake-up, so a loaded host stretches the fill). Then, with every interrupt
 *    masked, cm3_can_flush_bounded() sends them, as the node's reset report does, and the
 *    interrupt is turned on again. "can flush: accepted <n>, done <n>, onlines <n>, mirror
 *    dropped <n>, drained <n>, cut <n>", the last four the change of the counts from the
 *    interrupt's turning off to the flush's end, each end read with every interrupt masked.
 *  - "can: done".
 *
 * Every frame with TX_DONE is on UART1, in the order the model completed them, among the
 * ONLINEs (FLUSH's too: the flush sends the ring's bytes in their order); the test decodes the
 * file with fcn_tools.canmirror and compares it with the frames the events say were done, and the
 * ONLINEs with the count above.
 * Test code, like the rest of tests/: out of the MISRA scope.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "FreeRTOS.h"
#include "task.h"

#include "can/can_bits.h"
#include "can/can_frame.h"
#include "cm3_can.h"
#include "cm3_cpu.h"
#include "cm3_log.h"
#include "cm3_regs.h"
#include "cm3_reset.h"
#include "cm3_retained.h"
#include "cm3_stack.h"
#include "cm3_time.h"
#include "log/log.h"
#include "plat_can.h"
#include "platform.h"

static const char TAG[] = "canself";

#define CONTROL_PRIORITY (tskIDLE_PRIORITY + 2U)
#define CONTROL_STACK    768U /* words */
#define TEXT_MAX         160U
/* Far above the bus time of the frames a check waits for (8 frames take under 2.5 ms at
 * 500 kbit/s), so that only a lost outcome runs into it. */
#define WAIT_MS   2000U
#define SETTLE_MS 20U

typedef struct {
    uint32_t handle;
    uint32_t id;
    uint8_t flags;
    uint8_t dlc;
} spec_t;

static volatile uint32_t s_isr_calls;
/* The TX_DONE events take_events() saw since the last reset of s_done_count, for the checks that
 * look at their times; the ones past the array are only counted. */
static plat_can_event_t s_done[PLAT_CAN_TX_MAILBOXES];
static uint32_t s_done_count;

static void record_isr(void *context, uint32_t causes, BaseType_t *woken)
{
    (void)context;
    *woken = pdFALSE; /* nothing to wake: the task polls the FIFO */
    if ((causes & PLAT_CAN_IRQ_EVENT) != 0U) {
        s_isr_calls++;
    }
}

/* The frame of a spec: data byte i is the handle's low byte plus i, so that each frame on the
 * mirror can be told from the others. */
static can_frame_t frame_of(const spec_t *spec)
{
    can_frame_t frame;

    memset(&frame, 0, sizeof(frame));
    frame.id = spec->id;
    frame.flags = spec->flags;
    frame.dlc = spec->dlc;
    for (uint32_t i = 0U; i < sizeof(frame.data); i++) {
        frame.data[i] = (uint8_t)((spec->handle & 0xFFU) + i);
    }
    return frame;
}

static bool load(const spec_t *spec)
{
    const can_frame_t frame = frame_of(spec);

    return plat_can_tx(&frame, spec->handle);
}

/* An event's kind as one letter: D (TX_DONE), A (TX_ABORTED), S (STATE), ? (anything else). */
static char kind_letter(plat_can_event_kind_t kind)
{
    char letter = '?';

    if (kind == PLAT_CAN_EVENT_TX_DONE) {
        letter = 'D';
    } else if (kind == PLAT_CAN_EVENT_TX_ABORTED) {
        letter = 'A';
    } else if (kind == PLAT_CAN_EVENT_STATE) {
        letter = 'S';
    }
    return letter;
}

static void append(char *text, size_t size, const char *piece)
{
    const size_t used = strlen(text);

    (void)snprintf(&text[used], size - used, "%s", piece);
}

/* Take every event the FIFO holds into `text`; returns how many were outcomes (TX_DONE or
 * TX_ABORTED). */
static uint32_t take_events(char *text, size_t size)
{
    plat_can_event_t event;
    uint32_t outcomes = 0U;

    while (plat_can_event(&event)) {
        char piece[16];

        (void)snprintf(piece, sizeof(piece), "%s%lu%c", (text[0] == '\0') ? "" : " ",
                       (unsigned long)event.handle, kind_letter(event.kind));
        append(text, size, piece);
        if (event.kind == PLAT_CAN_EVENT_TX_DONE) {
            if (s_done_count < PLAT_CAN_TX_MAILBOXES) {
                s_done[s_done_count] = event;
            }
            s_done_count++;
        }
        if ((event.kind == PLAT_CAN_EVENT_TX_DONE) || (event.kind == PLAT_CAN_EVENT_TX_ABORTED)) {
            outcomes++;
        }
    }
    return outcomes;
}

/* Take events into `text` until `outcomes` outcomes have come, then those that follow within
 * SETTLE_MS (an extra outcome shows there); WAIT_MS at most. " (waited out)" ends the text if the
 * outcomes did not all come. */
static void take_outcomes(uint32_t outcomes, char *text, size_t size)
{
    const TickType_t start = xTaskGetTickCount();
    uint32_t taken = 0U;

    text[0] = '\0';
    for (;;) {
        taken += take_events(text, size);
        if ((taken >= outcomes) || ((xTaskGetTickCount() - start) >= pdMS_TO_TICKS(WAIT_MS))) {
            break;
        }
        vTaskDelay(1U);
    }
    vTaskDelay(pdMS_TO_TICKS(SETTLE_MS));
    taken += take_events(text, size);
    if (taken < outcomes) {
        append(text, size, " (waited out)");
    }
}

/* Wait until the controller has completed `count` frames with TX_DONE since `base`, counted in
 * its stats (the events stay untaken); false if that took longer than WAIT_MS. */
static bool wait_done(uint32_t base, uint32_t count)
{
    const TickType_t start = xTaskGetTickCount();
    cm3_can_stats_t stats;

    cm3_can_stats(&stats);
    while ((stats.tx_done - base) < count) {
        if ((xTaskGetTickCount() - start) >= pdMS_TO_TICKS(WAIT_MS)) {
            return false;
        }
        vTaskDelay(1U);
        cm3_can_stats(&stats);
    }
    return true;
}

static uint32_t done_so_far(void)
{
    cm3_can_stats_t stats;

    cm3_can_stats(&stats);
    return stats.tx_done;
}

static const char *verdict(bool accepted)
{
    return accepted ? "accepted" : "refused";
}

/* ------------------------------------------------------------------------------------ ORDER */
static const spec_t ORDER[] = {
    {101U, 0x300U, 0U, 1U},
    {102U, 0x100U, 0U, 2U},
    {103U, 0x00080000U, CAN_FLAG_EXT, 3U}, /* base identifier 0x002 */
    {104U, 0x100U, 0U, 4U},
    {105U, 0x002U, 0U, 5U},
    {106U, 0x100U, CAN_FLAG_RTR, 0U},
    {107U, 0x7FFU, 0U, 8U},
};

/* The ORDER spec with `handle`, or NULL. */
static const spec_t *order_spec(uint32_t handle)
{
    for (uint32_t i = 0U; i < (sizeof(ORDER) / sizeof(ORDER[0])); i++) {
        if (ORDER[i].handle == handle) {
            return &ORDER[i];
        }
    }
    return NULL;
}

/* Whether a TX_DONE of ORDER carries the times of the model's bus: submitted between `loaded_ns`
 * (before the loads) and its start of frame, on the bus for its stuffed length, and started no
 * earlier than `free_ns` (the previous frame's end plus the intermission; 0 for the first). */
static bool order_times_agree(const plat_can_event_t *event, uint64_t loaded_ns, uint64_t free_ns)
{
    const spec_t *const spec = order_spec(event->handle);
    can_bits_info_t bits;

    if (spec == NULL) {
        return false;
    }
    const can_frame_t frame = frame_of(spec);

    if (!can_bits_exact(&frame, &bits)) {
        return false;
    }
    return (loaded_ns <= event->submit_ns) && (event->submit_ns <= event->start_ns) &&
           (free_ns <= event->start_ns) &&
           ((event->eof_ns - event->start_ns) == can_bits_to_ns(bits.frame_bits, CM3_CAN_BITRATE));
}

static void check_order(void)
{
    char text[TEXT_MAX];
    uint32_t accepted = 0U;
    uint32_t agree = 0U;
    uint64_t free_ns = 0U;
    const uint64_t loaded_ns = plat_time_ns();

    s_done_count = 0U;
    taskENTER_CRITICAL();
    for (uint32_t i = 0U; i < (sizeof(ORDER) / sizeof(ORDER[0])); i++) {
        accepted += load(&ORDER[i]) ? 1U : 0U;
    }
    taskEXIT_CRITICAL();
    take_outcomes(accepted, text, sizeof(text));
    LOG_INF(TAG, "can order: accepted %lu; %s", (unsigned long)accepted, text);

    const uint32_t seen =
        (s_done_count < PLAT_CAN_TX_MAILBOXES) ? s_done_count : PLAT_CAN_TX_MAILBOXES;
    for (uint32_t i = 0U; i < seen; i++) {
        agree += order_times_agree(&s_done[i], loaded_ns, free_ns) ? 1U : 0U;
        free_ns = s_done[i].eof_ns + can_bits_to_ns(CAN_BITS_INTERMISSION, CM3_CAN_BITRATE);
    }
    LOG_INF(TAG, "can order times: %lu of %lu agree", (unsigned long)agree,
            (unsigned long)s_done_count);
}

/* ----------------------------------------------------------------------------------- REFUSE */
static void check_refuse(void)
{
    char text[TEXT_MAX];
    char first[TEXT_MAX];
    const uint32_t base = done_so_far();
    uint32_t accepted = 0U;
    bool ninth;

    taskENTER_CRITICAL();
    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        const spec_t spec = {201U + i, 0x200U + i, 0U, 8U};

        accepted += load(&spec) ? 1U : 0U;
    }
    {
        const spec_t spec = {209U, 0x209U, 0U, 8U};

        ninth = load(&spec);
    }
    taskEXIT_CRITICAL();

    /* The model has sent the eight; their events wait in the FIFO, so their mailboxes are still
     * in use. */
    const bool sent = wait_done(base, PLAT_CAN_TX_MAILBOXES);
    const spec_t tenth_spec = {210U, 0x20AU, 0U, 8U};
    const bool tenth = load(&tenth_spec);
    plat_can_event_t event;

    first[0] = '\0';
    if (plat_can_event(&event)) {
        (void)snprintf(first, sizeof(first), "%lu%c", (unsigned long)event.handle,
                       kind_letter(event.kind));
    }

    const spec_t eleventh_spec = {211U, 0x20BU, 0U, 8U};
    const bool eleventh = load(&eleventh_spec);

    /* The seven left of the eight, and the eleventh if it was accepted. */
    take_outcomes((PLAT_CAN_TX_MAILBOXES - 1U) + (eleventh ? 1U : 0U), text, sizeof(text));
    LOG_INF(TAG,
            "can refuse: accepted %lu of %lu, ninth %s, with 8 events untaken %s, after "
            "one taken %s%s",
            (unsigned long)accepted, (unsigned long)PLAT_CAN_TX_MAILBOXES, verdict(ninth),
            verdict(tenth), verdict(eleventh), sent ? "" : " (the eight were not sent)");
    LOG_INF(TAG, "can refuse events: %s %s", first, text);
}

/* ------------------------------------------------------------------------------------ ABORT */
static const spec_t ABORT_BEFORE[] = {
    {301U, 0x310U, 0U, 1U},
    {302U, 0x050U, 0U, 2U},
    {303U, 0x320U, 0U, 3U},
};
static const spec_t ABORT_AFTER[] = {
    {304U, 0x010U, 0U, 4U},
    {305U, 0x400U, 0U, 5U},
};

static void check_abort(void)
{
    char text[TEXT_MAX];
    const spec_t idle = {401U, 0x123U, 0U, 6U};

    taskENTER_CRITICAL();
    for (uint32_t i = 0U; i < (sizeof(ABORT_BEFORE) / sizeof(ABORT_BEFORE[0])); i++) {
        (void)load(&ABORT_BEFORE[i]);
    }
    plat_can_abort_tx();
    for (uint32_t i = 0U; i < (sizeof(ABORT_AFTER) / sizeof(ABORT_AFTER[0])); i++) {
        (void)load(&ABORT_AFTER[i]);
    }
    taskEXIT_CRITICAL();
    take_outcomes(5U, text, sizeof(text));
    LOG_INF(TAG, "can abort: %s", text);

    /* Nothing loaded: the pass finds nothing to take. */
    plat_can_abort_tx();
    (void)load(&idle);
    take_outcomes(1U, text, sizeof(text));
    LOG_INF(TAG, "can abort idle: %s", text);
}

/* ------------------------------------------------------------------------ ABORT IN THE MODEL */
static void check_abort_model(void)
{
    char text[TEXT_MAX];
    const spec_t after = {609U, 0x609U, 0U, 8U};

    /* Eight frames in bus order (601 first): handed to the model by one pass at the exit, which
     * puts 601 on the wire. */
    taskENTER_CRITICAL();
    for (uint32_t i = 0U; i < PLAT_CAN_TX_MAILBOXES; i++) {
        const spec_t spec = {601U + i, 0x600U + i, 0U, 8U};

        (void)load(&spec);
    }
    taskEXIT_CRITICAL();
    /* At once: the model holds the frames that have not reached the wire. */
    plat_can_abort_tx();
    take_outcomes(PLAT_CAN_TX_MAILBOXES, text, sizeof(text));
    {
        char rest[TEXT_MAX];

        (void)load(&after);
        take_outcomes(1U, rest, sizeof(rest));
        LOG_INF(TAG, "can abort model: %s %s", text, rest);
    }
}

/* ---------------------------------------------------------------------------------- INVALID */
static void check_invalid(void)
{
    char text[TEXT_MAX];
    const spec_t dlc9 = {501U, 0x501U, 0U, 9U};
    const spec_t wide = {502U, 0x800U, 0U, 2U};
    const spec_t good = {503U, 0x503U, 0U, 3U};
    const bool first = load(&dlc9);
    const bool second = load(&wide);
    const bool third = load(&good);

    take_outcomes(3U, text, sizeof(text));
    LOG_INF(TAG, "can invalid: %s %s %s; %s", verdict(first), verdict(second), verdict(third),
            text);
}

/* ------------------------------------------------------------------------------------ TIMER */
static void check_timer(void)
{
    char text[TEXT_MAX];
    const spec_t first = {701U, 0x701U, 0U, 8U};
    const spec_t second = {702U, 0x702U, 0U, 8U};
    cm3_can_stats_t before;
    cm3_can_stats_t after;

    /* Nothing is in the model: the wake-ups that follow are this check's (and, at most, the
     * 50 ms bound's and an ONLINE repeat's, which share the one-shot). Only TIMER1 can complete
     * the frames: nothing pends IRQ 31 while the task waits. */
    cm3_can_stats(&before);
    taskENTER_CRITICAL();
    (void)load(&first);
    (void)load(&second);
    taskEXIT_CRITICAL();
    /* IRQ 31's pass has run (it preempted the exit) and handed both frames to the model: the
     * timer's next expiry must now be no later than the end of the frame on the wire, not at the
     * 50 ms bound or an ONLINE. The pass may have left an earlier expiry armed (an ONLINE's due
     * first), so the counts left are read, not the reload value, which holds only the last
     * arming's. Read with TIMER1 held off, together with how many are done: once both are, the
     * timer is armed for something else, and the reading says nothing. The counts are read
     * before the expiry flag: an expiry between the two reads reloads the counter, but sets the
     * flag, and then reads as 0, due. */
    taskENTER_CRITICAL();
    const uint32_t value = TIMER1_VALUE;
    const uint32_t left = ((TIMER1_INTSTATUS & 1U) != 0U) ? 0U : value;
    cm3_can_stats(&after);
    taskEXIT_CRITICAL();
    const uint32_t done_at_read = after.tx_done - before.tx_done;

    take_outcomes(2U, text, sizeof(text));
    cm3_can_stats(&after);
    LOG_INF(TAG, "can timer: %s; wakeups %lu; expires in %lu counts with %lu done", text,
            (unsigned long)(after.timer_wakeups - before.timer_wakeups), (unsigned long)left,
            (unsigned long)done_at_read);
}

/* ------------------------------------------------------------------------------------ EPOCH */
/* ONLINEs to wait for: cm3_can_start()'s, then one from each of two TIMER1 one-shots in a row
 * (the second armed by the pass of the first). */
#define EPOCH_ONLINES 3U
/* The wait's bound, in polls of 20 ms: 5 s of guest time, far above the 400 ms it needs. */
#define EPOCH_POLLS 250U

static void check_epoch(void)
{
    cm3_can_stats_t stats;

    cm3_can_stats(&stats);
    for (uint32_t i = 0U; (i < EPOCH_POLLS) && (stats.link_onlines < EPOCH_ONLINES); i++) {
        vTaskDelay(pdMS_TO_TICKS(20U));
        cm3_can_stats(&stats);
    }
    LOG_INF(TAG, "can epoch: onlines %lu, synced %lu, before sync %lu, bad %lu",
            (unsigned long)stats.link_onlines, (unsigned long)stats.link_synced,
            (unsigned long)stats.rx_before_sync, (unsigned long)stats.link_bad);
}

/* ------------------------------------------------------------------------------------ FLUSH */
/* 380 frames of 20 bytes on the wire: 7,600 of the ring's 8,192 bytes (see the text above). */
#define FLUSH_FRAMES 380U
#define FLUSH_HANDLE 1000U

/* Take events until an outcome (TX_DONE or TX_ABORTED) comes, WAIT_MS at most; the outcome's
 * kind, or PLAT_CAN_EVENT_STATE if none came. Spins: a frame takes its bus time, far below a
 * tick, and the passes that complete it are interrupts. */
static plat_can_event_kind_t take_one_outcome(void)
{
    const TickType_t start = xTaskGetTickCount();
    plat_can_event_kind_t kind = PLAT_CAN_EVENT_STATE;
    plat_can_event_t event;
    bool waiting = true;

    while (waiting) {
        while (waiting && plat_can_event(&event)) {
            if ((event.kind == PLAT_CAN_EVENT_TX_DONE) ||
                (event.kind == PLAT_CAN_EVENT_TX_ABORTED)) {
                kind = event.kind;
                waiting = false;
            }
        }
        if ((xTaskGetTickCount() - start) >= pdMS_TO_TICKS(WAIT_MS)) {
            waiting = false;
        }
    }
    return kind;
}

static void check_flush(void)
{
    cm3_can_stats_t before;
    cm3_can_stats_t after;
    uint32_t accepted = 0U;
    uint32_t done = 0U;
    /* The counts are taken inside the masks, so that they cover exactly the window in which
     * the ring has no other consumer: an ONLINE that timer 1's pass queued before the transmit
     * interrupt went off, or one it queues at the end once the mask lifts, is sent by that
     * interrupt, not by the flush, and must not be counted against it. */
    uint32_t primask = cm3_irq_save();

    NVIC_ICER0 = NVIC_BIT_UART1_TX;
    cm3_can_stats(&before);
    cm3_irq_restore(primask);
    for (uint32_t i = 0U; i < FLUSH_FRAMES; i++) {
        const spec_t spec = {FLUSH_HANDLE + i, 0x400U + (i & 0xFFU), 0U, 8U};

        /* The model completes the frame after its bus time, on a pass that mirrors it into the
         * ring: its outcome is taken, so that the next frame finds a mailbox. */
        if (load(&spec)) {
            accepted++;
            done += (take_one_outcome() == PLAT_CAN_EVENT_TX_DONE) ? 1U : 0U;
        }
    }

    primask = cm3_irq_save();
    cm3_can_flush_bounded();
    cm3_can_stats(&after);
    cm3_irq_restore(primask);
    NVIC_ISER0 = NVIC_BIT_UART1_TX;

    LOG_INF(TAG,
            "can flush: accepted %lu, done %lu, onlines %lu, mirror dropped %lu, drained %lu, "
            "cut %lu",
            (unsigned long)accepted, (unsigned long)done,
            (unsigned long)(after.link_onlines - before.link_onlines),
            (unsigned long)(after.mirror_dropped - before.mirror_dropped),
            (unsigned long)(after.wire_tx_drained_at_reset - before.wire_tx_drained_at_reset),
            (unsigned long)(after.wire_tx_cut_at_reset - before.wire_tx_cut_at_reset));
}

/* ---------------------------------------------------------------------------------- control */
static StackType_t s_control_stack[CONTROL_STACK];
static StaticTask_t s_control_tcb;

static void control_task(void *argument)
{
    cm3_can_stats_t stats;

    (void)argument;
    plat_task_enter("control");
    plat_can_set_isr(record_isr, NULL);

    check_order();
    check_refuse();
    check_abort();
    check_abort_model();
    check_invalid();
    check_timer();
    check_epoch();

    cm3_can_stats(&stats);
    LOG_INF(TAG,
            "can stats: done %lu aborted %lu refused %lu mirror dropped %lu; model tx %lu "
            "failed %lu; isr calls %lu",
            (unsigned long)stats.tx_done, (unsigned long)stats.tx_aborted,
            (unsigned long)stats.tx_refused, (unsigned long)stats.mirror_dropped,
            (unsigned long)stats.model_tx_frames, (unsigned long)stats.tx_attempts_failed,
            (unsigned long)s_isr_calls);
    vTaskDelay(pdMS_TO_TICKS(100U)); /* UART1 sends the mirror */
    check_flush();
    LOG_INF(TAG, "can: done");
    vTaskSuspend(NULL);
}

static void reset_report(plat_reset_reason_t reason)
{
    (void)reason;
    cm3_log_panic();
    cm3_stack_print_report();
}

void TIMER0_Handler(void);

void TIMER0_Handler(void)
{
    cm3_time_wrap_handler();
}

int main(void)
{
    cm3_retained_open(false);
    cm3_reset_set_report(reset_report);

    cm3_time_start(false);
    NVIC_IPR(TIMER0_IRQ) = (uint8_t)CM3_PRIO_TIMER0;
    NVIC_ICPR0 = NVIC_BIT_TIMER0;
    NVIC_ISER0 = NVIC_BIT_TIMER0;
    cm3_log_start_ring(LOG_LEVEL_INFO);
    cm3_can_start();
    LOG_INF(TAG, "the CAN controller's checks");

    (void)xTaskCreateStatic(control_task, "control", CONTROL_STACK, NULL, CONTROL_PRIORITY,
                            s_control_stack, &s_control_tcb);
    cm3_stack_scheduler_starts();
    vTaskStartScheduler();
    plat_assert_failed(__FILE__, __LINE__);
}
