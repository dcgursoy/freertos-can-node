/* SPDX-License-Identifier: MIT */
/*
 * The CAN stand-in's own test on the Cortex-M3 (platform/cm3/cm3_can.c): the parts of its
 * contract that the node never reaches. The node's driver hands out at most one frame at a time
 * in practice (plat_can_tx() pends IRQ 31, which preempts the task at once), only valid frames,
 * never more than 8, and asks for an abort only on bus off or a stale mailbox, which an always
 * error-active stand-in never shows. So this program, not the node, loads several mailboxes
 * inside one critical section (which holds IRQ 31 off, CM3_PRIO_CAN below
 * configMAX_SYSCALL_INTERRUPT_PRIORITY), calls the abort among them, fills every mailbox and
 * hands over invalid frames. A program at 0x0 (ld/boot.ld, loaded by QEMU with -kernel), run by
 * tests/target/test_can_standin_cm3.py, which also reads UART1, the mirror.
 *
 * It links the node's platform with the kernel and nothing of app/. A recording ISR stands in
 * for the driver's (plat_can_set_isr()); this task takes the events. Each check logs one line,
 * the events in the order the FIFO gave them as "<handle><D|A>" (TX_DONE, TX_ABORTED):
 *
 *  - ORDER. Seven frames loaded inside one critical section, in an order that is not the bus's:
 *    after its exit IRQ 31 completes them by arbitration key, then load order, one event each.
 *    "can order: accepted <n>; <events>".
 *  - REFUSE. Eight frames loaded inside one critical section; the ninth plat_can_tx() is
 *    refused. After the exit the eight are done, but their events are untaken: a tenth call is
 *    refused as well. Once one event is taken, an eleventh is accepted.
 *    "can refuse: accepted <n> of 8, ninth <accepted|refused>, with 8 events untaken
 *    <accepted|refused>, after one taken <accepted|refused>" and "can refuse events: <events>".
 *  - ABORT. Inside one critical section three frames, then plat_can_abort_tx(), then two more:
 *    the three get TX_ABORTED, the two TX_DONE, all in bus order. Then an abort with every
 *    mailbox empty, and a frame after it, which must be done: the abort does not stick.
 *    "can abort: <events>" and "can abort idle: <events>".
 *  - INVALID. A frame with DLC 9 and a base-format frame with an identifier above 0x7FF are
 *    accepted and completed with TX_ABORTED, and never mirrored; a valid one after them is done.
 *    "can invalid: <accepted|refused> x3; <events>".
 *  - EPOCH. UART1 is a file here, so no SYNC ever comes: cm3_can_start() has queued a lone
 *    delimiter and ONLINE, and timer 1, a one-shot that its own interrupt arms again, repeats
 *    ONLINE every CM3_CAN_ONLINE_REPEAT_MS. The task waits (bounded) for three ONLINEs: the
 *    start's and those of two one-shots in a row, so that the re-arming in the interrupt is
 *    shown to work, not only the first expiry. Nothing is received.
 *    "can epoch: onlines <n>, synced <n>, before sync <n>, bad <n>".
 *  - "can stats: done <n> aborted <n> refused <n> mirror dropped <n>; isr calls <n>".
 *  - FLUSH, once UART1 has had time to send the mirror. With UART1's transmit interrupt off at
 *    the NVIC, so that the ring keeps what IRQ 31 mirrors, as under plat_reset()'s mask, 400
 *    frames are sent one at a time (each event taken), 8,000 bytes on the wire: more than the
 *    2 KiB the ring held before, less than CM3_CAN_MIRROR_RING_BYTES with room for the ONLINE
 *    repeats meanwhile. Then, with every interrupt masked, cm3_can_flush_bounded() sends them,
 *    as the node's reset report does, and the interrupt is turned on again. "can flush:
 *    accepted <n>, onlines <n>, mirror dropped <n>, drained <n>, cut <n>", the last four the
 *    change of the counts from the interrupt's turning off to the flush's end, each end read
 *    with every interrupt masked.
 *  - "can: done".
 *
 * Every frame with TX_DONE is on UART1, in the order IRQ 31 completed them, among the ONLINEs
 * (FLUSH's too: the flush sends the ring's bytes in their order);
 * the test decodes the file with fcn_tools.canmirror and compares it with the frames the checks
 * expect, and the ONLINEs with the count above.
 * Test code, like the rest of tests/: out of the MISRA scope.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "FreeRTOS.h"
#include "task.h"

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
#define EVENTS_MAX       16U
#define TEXT_MAX         160U

typedef struct {
    uint32_t handle;
    uint32_t id;
    uint8_t flags;
    uint8_t dlc;
} spec_t;

static volatile uint32_t s_isr_calls;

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

/* An event's kind as one letter: D (TX_DONE), A (TX_ABORTED), ? (anything else). */
static char kind_letter(plat_can_event_kind_t kind)
{
    char letter = '?';

    if (kind == PLAT_CAN_EVENT_TX_DONE) {
        letter = 'D';
    } else if (kind == PLAT_CAN_EVENT_TX_ABORTED) {
        letter = 'A';
    }
    return letter;
}

/* Take every event the FIFO holds and write them as "<handle><D|A>" into `text`. */
static void take_events(char *text, size_t size)
{
    plat_can_event_t event;
    size_t used = 0U;

    text[0] = '\0';
    while (plat_can_event(&event)) {
        const char kind = kind_letter(event.kind);
        const int n = snprintf(&text[used], size - used, "%s%lu%c", (used == 0U) ? "" : " ",
                               (unsigned long)event.handle, kind);

        if ((n > 0) && ((size_t)n < (size - used))) {
            used += (size_t)n;
        }
    }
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

static void check_order(void)
{
    char text[TEXT_MAX];
    uint32_t accepted = 0U;

    taskENTER_CRITICAL();
    for (uint32_t i = 0U; i < (sizeof(ORDER) / sizeof(ORDER[0])); i++) {
        accepted += load(&ORDER[i]) ? 1U : 0U;
    }
    taskEXIT_CRITICAL();
    take_events(text, sizeof(text));
    LOG_INF(TAG, "can order: accepted %lu; %s", (unsigned long)accepted, text);
}

/* ----------------------------------------------------------------------------------- REFUSE */
static void check_refuse(void)
{
    char text[TEXT_MAX];
    plat_can_event_t event;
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

    /* IRQ 31 has completed the eight; their events wait in the FIFO. */
    const spec_t tenth_spec = {210U, 0x20AU, 0U, 8U};
    const bool tenth = load(&tenth_spec);
    char first[16];

    (void)plat_can_event(&event);
    (void)snprintf(first, sizeof(first), "%lu%c", (unsigned long)event.handle,
                   kind_letter(event.kind));

    const spec_t eleventh_spec = {211U, 0x20BU, 0U, 8U};
    const bool eleventh = load(&eleventh_spec);

    take_events(text, sizeof(text));
    LOG_INF(TAG,
            "can refuse: accepted %lu of %lu, ninth %s, with 8 events untaken %s, after "
            "one taken %s",
            (unsigned long)accepted, (unsigned long)PLAT_CAN_TX_MAILBOXES, verdict(ninth),
            verdict(tenth), verdict(eleventh));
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
    take_events(text, sizeof(text));
    LOG_INF(TAG, "can abort: %s", text);

    /* Nothing loaded: IRQ 31 runs at once and finds nothing to take. */
    plat_can_abort_tx();
    (void)load(&idle);
    take_events(text, sizeof(text));
    LOG_INF(TAG, "can abort idle: %s", text);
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

    take_events(text, sizeof(text));
    LOG_INF(TAG, "can invalid: %s %s %s; %s", verdict(first), verdict(second), verdict(third),
            text);
}

/* ------------------------------------------------------------------------------------ EPOCH */
/* ONLINEs to wait for: cm3_can_start()'s, then one from each of two timer 1 one-shots in a row
 * (the second armed by the first one's interrupt). */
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
/* 400 frames of 20 bytes on the wire: 8,000 of the ring's 8,192 bytes (see the text above). */
#define FLUSH_FRAMES 400U
#define FLUSH_HANDLE 1000U

static void check_flush(void)
{
    cm3_can_stats_t before;
    cm3_can_stats_t after;
    plat_can_event_t event;
    uint32_t accepted = 0U;
    /* The counts are taken inside the masks, so that they cover exactly the window in which
     * the ring has no other consumer: an ONLINE that timer 1 queued before the transmit
     * interrupt went off, or one it queues at the end once the mask lifts, is sent by that
     * interrupt, not by the flush, and must not be counted against it. */
    uint32_t primask = cm3_irq_save();

    NVIC_ICER0 = NVIC_BIT_UART1_TX;
    cm3_can_stats(&before);
    cm3_irq_restore(primask);
    for (uint32_t i = 0U; i < FLUSH_FRAMES; i++) {
        const spec_t spec = {FLUSH_HANDLE + i, 0x400U + (i & 0xFFU), 0U, 8U};

        /* IRQ 31 completes the frame at once (no critical section holds it off): its event is
         * there to take, and its bytes are in the ring. */
        accepted += load(&spec) ? 1U : 0U;
        while (plat_can_event(&event)) {
            /* taken: the next frame finds a mailbox */
        }
    }

    primask = cm3_irq_save();
    cm3_can_flush_bounded();
    cm3_can_stats(&after);
    cm3_irq_restore(primask);
    NVIC_ISER0 = NVIC_BIT_UART1_TX;

    LOG_INF(TAG, "can flush: accepted %lu, onlines %lu, mirror dropped %lu, drained %lu, cut %lu",
            (unsigned long)accepted, (unsigned long)(after.link_onlines - before.link_onlines),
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
    check_invalid();
    check_epoch();

    cm3_can_stats(&stats);
    LOG_INF(TAG, "can stats: done %lu aborted %lu refused %lu mirror dropped %lu; isr calls %lu",
            (unsigned long)stats.tx_done, (unsigned long)stats.tx_aborted,
            (unsigned long)stats.tx_refused, (unsigned long)stats.mirror_dropped,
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
    LOG_INF(TAG, "the CAN stand-in's checks");

    (void)xTaskCreateStatic(control_task, "control", CONTROL_STACK, NULL, CONTROL_PRIORITY,
                            s_control_stack, &s_control_tcb);
    cm3_stack_scheduler_starts();
    vTaskStartScheduler();
    plat_assert_failed(__FILE__, __LINE__);
}
