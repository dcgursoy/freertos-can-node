/* SPDX-License-Identifier: MIT */
/*
 * The FreeRTOS self-test of the Cortex-M3 build: the node's platform layer under the real
 * kernel, port and NVIC of QEMU's mps2-an385, checked where the node itself cannot show it. A
 * program at 0x0 (linked with platform/cm3/ld/boot.ld, loaded by QEMU with -kernel in place of
 * the bootloader), run by tests/target/test_rtos_selftest_cm3.py through fcn_tools.qemu.
 *
 * It links the node's platform (fcn_cm3_node: the log ring, the stack report, the kernel's hooks;
 * fcn_cm3_board: time, resets, the retained cell) with the kernel, and nothing of app/. One QEMU
 * process runs it six times: each start opens the retained cell as the node does, reads the
 * reason the previous start left there, and does the step its number (the cell's count of
 * resets since power-on) names. Each start logs
 *   selftest: start <n> of 6: reset cause <REASON>, expected <REASON>
 * and "selftest: FAILED: ..." on anything unexpected.
 *
 *   start 1  (POWER_ON)       the checks of one run, then configASSERT(false): ASSERT
 *   start 2  (ASSERT)         a task whose frame is larger than its stack: STACK_OVERFLOW
 *   start 3  (STACK_OVERFLOW) pvPortMalloc() of more than the heap: MALLOC_FAILED
 *   start 4  (MALLOC_FAILED)  newlib's malloc(), which ends in _sbrk(): MALLOC_FAILED
 *   start 5  (MALLOC_FAILED)  an undefined instruction: IMAGE_FAULT
 *   start 6  (IMAGE_FAULT)    "selftest: done", then the control task suspends (the harness
 *                             ends the run with a kill)
 *
 * Each of starts 1 to 5 holds the drain (UART0's interrupt) off at the NVIC before it logs the
 * line that names its step, "selftest: next: <step>", so that the line is still in the ring when
 * the step fails: only the fatal path's flush (cm3_fatal_flush(), cm3_log_panic()) can bring it
 * out, and it must come out before the FATAL line. On a real UART the ring routinely holds the
 * lines that explain a failure; in QEMU the drain sends at once, so without the hold nothing
 * would show whether a fatal path flushes.
 *
 * The checks of start 1, each a line the test reads (numbers only, it judges them):
 *  - TIME. Timer 0 is preloaded half a second before its wrap; for 1.5 s a task reads
 *    plat_time_ns() as fast as it can and timer 1's interrupt (IRQ 9, at CM3_PRIO_CAN, an
 *    interrupt that arrives whenever the timer says, not where the code asks) reads it every
 *    millisecond. Each context checks its own reads, and both check against one shared last
 *    value inside a critical section: "time: task reads <n>, isr reads <n>, backwards: task
 *    <n> isr <n> shared <n>; wraps before <n> after <n>". Timer 0's interrupt (0x80) is above
 *    both, so there its wrap is counted before a read could find it pending; the read's other
 *    half, the pending flag, is checked with timer 0 held off: PRIMASK set, timer 0 preloaded a
 *    millisecond before its wrap, plat_time_ns() read until it has seen the wrap pending many
 *    times, then once more after the unmask, when the handler has counted it: "time masked:
 *    reads <n>, with the wrap pending <n>, backwards <n>; wraps before <n> after <n>".
 *  - CRITICAL. IRQ 31 at CM3_PRIO_CAN, as the node's CAN controller has it, pended inside
 *    taskENTER_CRITICAL(): it must stay pending and not run until taskEXIT_CRITICAL(), and run
 *    at once when pended outside one: "critical: basepri 0x.., held off <n> of 20, taken at
 *    the exit <n> of 20, taken at once outside <n> of 20".
 *  - LOG. 100 lines 20 ms apart through the ring, while timer 1's interrupt logs a numbered line
 *    of its own every 10 ms (the sink's handler-mode form, taskENTER_CRITICAL_FROM_ISR); then,
 *    with the drain (UART0's interrupt) held off at the NVIC, 200 lines, with the interrupt
 *    logging one every millisecond and the task waiting for one every 5 lines, so that the
 *    ring fills with both and then drops from both: "log: paced 100 lines and <n> from an isr,
 *    <n> into the ring, <n> dropped" and "log: flood 200 lines and <n> from an isr, <n> into the
 *    ring, <n> dropped, ring peak <n> of 4096 bytes". The lines themselves are on the console.
 *  - CONTENTION. The writers' critical section in task mode, which the phases above can hardly
 *    show (the interrupt seldom lands inside the task's copy into the ring): the task logs long
 *    lines back to back, as fast as it can, while timer 1's interrupt logs a short numbered line
 *    every CONTENTION_PERIOD_US, so that the interrupt lands in the task's copy many times. The
 *    drain is held off while they fill the ring (with QEMU's UART it would take most of the
 *    time, and the task would mostly wait for it); at the first line dropped the task pauses
 *    timer 1, lets the drain empty the ring and goes on: at least CONTENTION_ROUNDS times, and
 *    until timer 1's interrupt has logged CONTENTION_ISR_MIN lines in all. Timer 1 runs on host
 *    time (no -icount), so a loaded host lets fewer of its interrupts land in a round and the
 *    phase runs more rounds, up to CONTENTION_ROUNDS_MAX: the test reads the cap's end as host
 *    load, not as a result. Every line must still arrive whole, and the counts must agree:
 *    "log: contention <n> lines and <n> from an isr, <n> into the ring, <n> dropped, <n>
 *    rounds", between the lines "contention: begin" and that one.
 *  - STACK. A task calls a function with a 600-byte frame and reads its own peak
 *    (plat_stack_report()) before and after: "stack: 600-byte frame: peak before <n>, after
 *    <n>, of <n> bytes". Then it asks plat_stack_task() for each task of the report, and for
 *    names not registered: "stack: query of <n> tasks, <n> differ from the report, <n> unknown
 *    names found".
 *
 * QEMU runs without -icount: the durations here pace the checks and are never figures.
 * Test code, like the rest of tests/: out of the MISRA scope.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "FreeRTOS.h"
#include "task.h"

#include "cm3_cpu.h"
#include "cm3_log.h"
#include "cm3_regs.h"
#include "cm3_reset.h"
#include "cm3_retained.h"
#include "cm3_stack.h"
#include "cm3_time.h"
#include "log/log.h"
#include "platform.h"
#include "retained_cell.h"

static const char TAG[] = "selftest";

#define STARTS 6U

/* The reason each start must read: the one the start before it left. */
static const plat_reset_reason_t EXPECTED_CAUSE[STARTS] = {
    PLAT_RESET_POWER_ON,      PLAT_RESET_ASSERT,        PLAT_RESET_STACK_OVERFLOW,
    PLAT_RESET_MALLOC_FAILED, PLAT_RESET_MALLOC_FAILED, PLAT_RESET_IMAGE_FAULT,
};

#define CONTROL_PRIORITY  (tskIDLE_PRIORITY + 2U)
#define DEEP_PRIORITY     (tskIDLE_PRIORITY + 3U)
#define CONTROL_STACK     512U /* words */
#define DEEP_STACK        512U
#define OVERFLOW_STACK    128U
#define OVERFLOW_GUARD    64U
#define OVERFLOW_FRAME    640U /* bytes: more than OVERFLOW_STACK words, less than with the guard */
#define KNOWN_FRAME       600U
#define CRITICAL_ROUNDS   20U
#define PACED_LINES       100U
#define PACED_PERIOD_MS   20U /* 50 lines a second */
#define FLOOD_LINES       200U
#define TIME_TEST_MS      1500U
#define PRELOAD_COUNTS    (CM3_CLOCK_HZ / 2U) /* timer 0 wraps half a second after the preload */
#define TIMER1_RELOAD_1MS ((CM3_CLOCK_HZ / 1000U) - 1U)
#define HOLD_NS           200000U /* how long a critical section holds IRQ 31 pending */
#define MASKED_PRELOAD    (CM3_CLOCK_HZ / 1000U) /* timer 0 wraps a millisecond after */
#define MASKED_PENDING    1000U                  /* reads with the wrap pending before the unmask */
#define MASKED_READS_MAX  5000000U               /* in case the wrap never comes */
#define ISR_PACED_EVERY   10U /* timer 1's interrupts (1 ms) per line in the paced phase */
#define FLOOD_WAIT_EVERY  5U  /* flood lines per wait for a line from the interrupt */
#define FLOOD_ISR_AFTER   10U /* lines from the interrupt after the flood, the ring full */
#define FLOOD_WAIT_NS     50000000U

/* CONTENTION */
#define CONTENTION_PERIOD_US     100U
#define TIMER1_RELOAD_CONTENTION (((CM3_CLOCK_HZ / 1000000U) * CONTENTION_PERIOD_US) - 1U)
#define CONTENTION_ROUNDS        40U    /* times the ring is filled, at least */
#define CONTENTION_ISR_MIN       200U   /* timer 1's lines in all before the phase ends */
#define CONTENTION_ROUNDS_MAX    400U   /* the cap, if the host holds timer 1 off */
#define CONTENTION_LINES_MAX     20000U /* in case nothing is ever dropped */
#define CONTENTION_DRAIN_MS      30U    /* the drain sends 4 KiB */

static uint32_t s_start; /* this start's number, 1 to STARTS */
static TaskHandle_t s_control;

/* What timer 1's interrupt does (every 1 ms, or every CONTENTION_PERIOD_US): the reads of TIME,
 * or the lines of LOG and CONTENTION. */
typedef enum {
    TIMER1_TIME,
    TIMER1_LOG_PACED,
    TIMER1_LOG_FLOOD,
    TIMER1_LOG_CONTENTION
} timer1_mode_t;

static volatile timer1_mode_t s_timer1_mode;
static volatile uint32_t s_timer1_ticks;
static volatile uint32_t s_isr_paced_lines; /* lines the interrupt handed to the log */
static volatile uint32_t s_isr_flood_lines;
static volatile uint32_t s_isr_contention_lines;

static void timer1_start_every(timer1_mode_t mode, uint32_t reload)
{
    s_timer1_mode = mode;
    s_timer1_ticks = 0U;
    TIMER1_CTRL = 0U;
    TIMER1_INTSTATUS = 1U;
    TIMER1_RELOAD = reload;
    TIMER1_VALUE = reload;
    NVIC_IPR(TIMER1_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_TIMER1;
    NVIC_ISER0 = NVIC_BIT_TIMER1;
    TIMER1_CTRL = TIMER_CTRL_ENABLE | TIMER_CTRL_IRQEN;
}

static void timer1_start(timer1_mode_t mode)
{
    timer1_start_every(mode, TIMER1_RELOAD_1MS);
}

static void timer1_stop(void)
{
    TIMER1_CTRL = 0U;
    NVIC_ICER0 = NVIC_BIT_TIMER1;
    NVIC_ICPR0 = NVIC_BIT_TIMER1;
}

/* ---------------------------------------------------------------------------------- TIME */
static volatile uint64_t s_shared_last;
static volatile uint32_t s_shared_backwards;
static volatile uint64_t s_isr_last;
static volatile uint32_t s_isr_backwards;
static volatile uint32_t s_isr_reads;

/* A read checked against the last read of any context. Inside a critical section (task) or its
 * FROM_ISR form (timer 1's interrupt), so that read and check are one step for both; timer 0's
 * interrupt, above every critical section, can still come in the middle of the read. */
static void shared_read(void)
{
    const uint64_t now = plat_time_ns();

    if (now < s_shared_last) {
        s_shared_backwards++;
    }
    s_shared_last = now;
}

static void timer1_time(void)
{
    const uint64_t now = plat_time_ns();

    if (now < s_isr_last) {
        s_isr_backwards++;
    }
    s_isr_last = now;
    s_isr_reads++;

    const UBaseType_t saved = taskENTER_CRITICAL_FROM_ISR();

    shared_read();
    taskEXIT_CRITICAL_FROM_ISR(saved);
}

void TIMER1_Handler(void);

void TIMER1_Handler(void)
{
    TIMER1_INTSTATUS = 1U;
    s_timer1_ticks++;

    switch (s_timer1_mode) {
    case TIMER1_LOG_PACED:
        if ((s_timer1_ticks % ISR_PACED_EVERY) == 0U) {
            s_isr_paced_lines++;
            LOG_INF(TAG, "isr paced line %lu", (unsigned long)s_isr_paced_lines);
        }
        break;
    case TIMER1_LOG_FLOOD:
        s_isr_flood_lines++;
        LOG_INF(TAG, "isr flood line %lu", (unsigned long)s_isr_flood_lines);
        break;
    case TIMER1_LOG_CONTENTION:
        s_isr_contention_lines++;
        LOG_INF(TAG, "isr contention line %lu", (unsigned long)s_isr_contention_lines);
        break;
    default:
        timer1_time();
        break;
    }
}

static void check_time(void)
{
    uint64_t task_last = 0U;
    uint32_t task_reads = 0U;
    uint32_t task_backwards = 0U;
    uint32_t wraps_before;

    /* Timer 0 half a second before its wrap. Time jumps forward here (by about 171 s): the
     * counter is moved, the wrap count kept. */
    taskENTER_CRITICAL();
    TIMER0_VALUE = PRELOAD_COUNTS;
    wraps_before = (uint32_t)(cm3_time_counts() >> 32U);
    taskEXIT_CRITICAL();

    timer1_start(TIMER1_TIME);

    const TickType_t begin = xTaskGetTickCount();

    while ((TickType_t)(xTaskGetTickCount() - begin) < pdMS_TO_TICKS(TIME_TEST_MS)) {
        const uint64_t now = plat_time_ns();

        if (now < task_last) {
            task_backwards++;
        }
        task_last = now;
        task_reads++;

        taskENTER_CRITICAL();
        shared_read();
        taskEXIT_CRITICAL();
    }

    timer1_stop();

    const uint32_t wraps_after = (uint32_t)(cm3_time_counts() >> 32U);

    LOG_INF(TAG,
            "time: task reads %lu, isr reads %lu, backwards: task %lu isr %lu shared %lu; "
            "wraps before %lu after %lu",
            (unsigned long)task_reads, (unsigned long)s_isr_reads, (unsigned long)task_backwards,
            (unsigned long)s_isr_backwards, (unsigned long)s_shared_backwards,
            (unsigned long)wraps_before, (unsigned long)wraps_after);
}

/* The read with timer 0's interrupt held off across its wrap (PRIMASK): only the pending flag
 * can tell the read that the counter has started again. */
static void check_time_masked(void)
{
    uint32_t reads = 0U;
    uint32_t pending_reads = 0U;
    uint32_t backwards = 0U;
    const uint32_t primask = cm3_irq_save();
    const uint32_t wraps_before = (uint32_t)(cm3_time_counts() >> 32U);

    TIMER0_VALUE = MASKED_PRELOAD;

    uint64_t last = plat_time_ns();

    while ((pending_reads < MASKED_PENDING) && (reads < MASKED_READS_MAX)) {
        const uint64_t now = plat_time_ns();

        if (now < last) {
            backwards++;
        }
        last = now;
        reads++;
        if ((TIMER0_INTSTATUS & 1U) != 0U) {
            pending_reads++;
        }
    }
    cm3_irq_restore(primask);
    cm3_barrier();

    /* Timer 0's handler has run and counted the wrap. */
    const uint64_t after = plat_time_ns();

    if (after < last) {
        backwards++;
    }
    reads++;

    const uint32_t wraps_after = (uint32_t)(cm3_time_counts() >> 32U);

    LOG_INF(TAG,
            "time masked: reads %lu, with the wrap pending %lu, backwards %lu; wraps before %lu "
            "after %lu",
            (unsigned long)reads, (unsigned long)pending_reads, (unsigned long)backwards,
            (unsigned long)wraps_before, (unsigned long)wraps_after);
}

/* ------------------------------------------------------------------------------ CRITICAL */
static volatile uint32_t s_irq31_runs;

void IRQ31_Handler(void);

void IRQ31_Handler(void)
{
    s_irq31_runs++;
}

static bool irq31_pending(void)
{
    return (NVIC_ISPR0 & NVIC_BIT_SOFT) != 0U;
}

static void check_critical(void)
{
    uint32_t held_off = 0U;
    uint32_t taken_at_exit = 0U;
    uint32_t taken_outside = 0U;
    uint32_t basepri = 0U;

    NVIC_IPR(CM3_SOFT_IRQ) = (uint8_t)CM3_PRIO_CAN;
    NVIC_ICPR0 = NVIC_BIT_SOFT;
    NVIC_ISER0 = NVIC_BIT_SOFT;

    for (uint32_t round = 0U; round < CRITICAL_ROUNDS; round++) {
        taskENTER_CRITICAL();
        basepri = cm3_basepri();

        const uint32_t before = s_irq31_runs;

        NVIC_ISPR0 = NVIC_BIT_SOFT;
        cm3_barrier();

        /* Long enough for many of QEMU's translated blocks, between which it takes
         * interrupts. */
        const uint64_t until = plat_time_ns() + HOLD_NS;

        while (plat_time_ns() < until) {
            /* IRQ 31 must stay pending */
        }
        if ((s_irq31_runs == before) && irq31_pending()) {
            held_off++;
        }
        taskEXIT_CRITICAL();
        cm3_barrier();
        if ((s_irq31_runs == (before + 1U)) && !irq31_pending()) {
            taken_at_exit++;
        }

        /* The control: outside a critical section the same interrupt runs at once. */
        const uint32_t outside = s_irq31_runs;

        NVIC_ISPR0 = NVIC_BIT_SOFT;
        cm3_barrier();
        if (s_irq31_runs == (outside + 1U)) {
            taken_outside++;
        }
    }

    NVIC_ICER0 = NVIC_BIT_SOFT;
    LOG_INF(TAG,
            "critical: basepri 0x%02lx, held off %lu of %lu, taken at the exit %lu of %lu, "
            "taken at once outside %lu of %lu",
            (unsigned long)basepri, (unsigned long)held_off, (unsigned long)CRITICAL_ROUNDS,
            (unsigned long)taken_at_exit, (unsigned long)CRITICAL_ROUNDS,
            (unsigned long)taken_outside, (unsigned long)CRITICAL_ROUNDS);
}

/* ----------------------------------------------------------------------------------- LOG */
/* Long enough that the ring (4096 bytes) holds a few dozen flood lines, not all 200. */
static const char FILL[] = "the drain is held off, so these lines fill the ring";
/* With FILL, it makes a contention line long (its copy into the ring takes a while), but shorter
 * than LOG_LINE_MAX, so that no line is cut. */
static const char LONG[] = "a long line takes long to copy";

/* Wait until timer 1's interrupt has handed `lines` flood lines to the log in all, or 50 ms. */
static void wait_for_isr_lines(uint32_t lines)
{
    const uint64_t until = plat_time_ns() + FLOOD_WAIT_NS;

    while ((s_isr_flood_lines < lines) && (plat_time_ns() < until)) {
        /* the interrupt comes every millisecond */
    }
}

static void check_log(void)
{
    cm3_log_stats_t before;
    cm3_log_stats_t after;
    TickType_t wake = xTaskGetTickCount();

    cm3_log_stats(&before);
    timer1_start(TIMER1_LOG_PACED);
    for (uint32_t i = 1U; i <= PACED_LINES; i++) {
        LOG_INF(TAG, "ring paced line %lu of %lu", (unsigned long)i, (unsigned long)PACED_LINES);
        vTaskDelayUntil(&wake, pdMS_TO_TICKS(PACED_PERIOD_MS));
    }
    timer1_stop();
    cm3_log_stats(&after);
    LOG_INF(TAG, "log: paced %lu lines and %lu from an isr, %lu into the ring, %lu dropped",
            (unsigned long)PACED_LINES, (unsigned long)s_isr_paced_lines,
            (unsigned long)(after.lines - before.lines),
            (unsigned long)(after.dropped - before.dropped));
    vTaskDelay(pdMS_TO_TICKS(100U)); /* the drain empties the ring */

    /* The drain is held off at the NVIC, not by a critical section, which would hold timer 1's
     * interrupt off as well. A line put meanwhile pends the drain, which runs once enabled. */
    NVIC_ICER0 = NVIC_BIT_UART0_TX;
    cm3_barrier();
    cm3_log_stats(&before);
    timer1_start(TIMER1_LOG_FLOOD);
    for (uint32_t i = 1U; i <= FLOOD_LINES; i++) {
        LOG_INF(TAG, "ring flood line %lu of %lu: %s", (unsigned long)i, (unsigned long)FLOOD_LINES,
                FILL);
        if ((i % FLOOD_WAIT_EVERY) == 0U) {
            wait_for_isr_lines(s_isr_flood_lines + 1U);
        }
    }
    /* The ring is full by now: these are dropped (all but what fits into its last bytes). */
    wait_for_isr_lines(s_isr_flood_lines + FLOOD_ISR_AFTER);
    timer1_stop();
    cm3_log_stats(&after);
    NVIC_ISER0 = NVIC_BIT_UART0_TX;
    vTaskDelay(pdMS_TO_TICKS(100U));
    LOG_INF(TAG,
            "log: flood %lu lines and %lu from an isr, %lu into the ring, %lu dropped, ring peak "
            "%lu of %lu bytes",
            (unsigned long)FLOOD_LINES, (unsigned long)s_isr_flood_lines,
            (unsigned long)(after.lines - before.lines),
            (unsigned long)(after.dropped - before.dropped), (unsigned long)after.peak_bytes,
            (unsigned long)CM3_LOG_RING_BYTES);
}

/* The task's lines and timer 1's, against each other in the ring: the task's are long (a copy
 * into the ring that takes a while, which the interrupt lands in), and it writes them back to
 * back while the drain is held off, until the ring is full; as many rounds as it takes for the
 * interrupt to log CONTENTION_ISR_MIN lines, within the cap (see the top of this file). */
static void check_contention(void)
{
    cm3_log_stats_t before;
    cm3_log_stats_t after;
    cm3_log_stats_t now;
    uint32_t lines = 0U;
    uint32_t rounds = 0U;

    LOG_INF(TAG, "contention: begin");
    vTaskDelay(pdMS_TO_TICKS(100U)); /* the drain empties the ring */
    cm3_log_stats(&before);
    uint32_t dropped = before.dropped;

    s_isr_contention_lines = 0U;
    NVIC_ICER0 = NVIC_BIT_UART0_TX;
    cm3_barrier();
    timer1_start_every(TIMER1_LOG_CONTENTION, TIMER1_RELOAD_CONTENTION);
    while (((rounds < CONTENTION_ROUNDS) || (s_isr_contention_lines < CONTENTION_ISR_MIN)) &&
           (rounds < CONTENTION_ROUNDS_MAX) && (lines < CONTENTION_LINES_MAX)) {
        lines++;
        LOG_INF(TAG, "ring contention line %lu: %s; %s", (unsigned long)lines, FILL, LONG);
        cm3_log_stats(&now);
        if (now.dropped != dropped) {
            /* The ring is full: the drain empties it, with timer 1 paused. */
            rounds++;
            timer1_stop();
            NVIC_ISER0 = NVIC_BIT_UART0_TX;
            vTaskDelay(pdMS_TO_TICKS(CONTENTION_DRAIN_MS));
            NVIC_ICER0 = NVIC_BIT_UART0_TX;
            cm3_barrier();
            cm3_log_stats(&now);
            dropped = now.dropped;
            timer1_start_every(TIMER1_LOG_CONTENTION, TIMER1_RELOAD_CONTENTION);
        }
    }
    timer1_stop();
    cm3_log_stats(&after);
    NVIC_ISER0 = NVIC_BIT_UART0_TX;
    vTaskDelay(pdMS_TO_TICKS(100U));
    LOG_INF(TAG,
            "log: contention %lu lines and %lu from an isr, %lu into the ring, %lu dropped, %lu "
            "rounds",
            (unsigned long)lines, (unsigned long)s_isr_contention_lines,
            (unsigned long)(after.lines - before.lines),
            (unsigned long)(after.dropped - before.dropped), (unsigned long)rounds);
}

/* --------------------------------------------------------------------------------- STACK */
static StackType_t s_deep_stack[DEEP_STACK];
static StaticTask_t s_deep_tcb;
static uint32_t s_deep_before;
static uint32_t s_deep_after;
static uint32_t s_deep_configured;
static volatile uint8_t s_sink;  /* keeps the frames */
static uint32_t s_query_tasks;   /* tasks of the report that plat_stack_task() was asked for */
static uint32_t s_query_differ;  /* ... of which it did not give the report's entry */
static uint32_t s_query_unknown; /* names not registered that it found or wrote */

/* plat_stack_task() against plat_stack_report(), called by the deep task, `self`. The other
 * tasks do not run between the two calls, as the deep task is above them, and a handler runs
 * on the main stack: their entries must be the same. The deep task's own peak can grow between
 * the calls (an exception frame goes onto its stack), so its query may give a larger peak. */
static void check_query(const char *self)
{
    static const char *const unknown[] = {"dee", "nosuch", "control-and-more"};
    /* Static: the deep task's peak after the known frame is a figure of the test (the reset's
     * report must show it), and this check, which runs after it, must not go deeper. */
    static plat_stack_info_t report[8];
    static plat_stack_info_t one;
    const size_t count = plat_stack_report(report, sizeof(report) / sizeof(report[0]));

    for (size_t i = 0U; i < count; i++) {
        const bool own = (strcmp(report[i].name, self) == 0);

        (void)memset(&one, 0, sizeof(one));
        s_query_tasks++;

        if (!plat_stack_task(report[i].name, &one) ||
            (strncmp(one.name, report[i].name, sizeof(one.name)) != 0) ||
            (own ? (one.peak_bytes < report[i].peak_bytes)
                 : (one.peak_bytes != report[i].peak_bytes)) ||
            (one.start_bytes != report[i].start_bytes) ||
            (one.size_bytes != report[i].size_bytes) ||
            (one.configured_bytes != report[i].configured_bytes)) {
            s_query_differ++;
        }
    }

    for (size_t i = 0U; i < (sizeof(unknown) / sizeof(unknown[0])); i++) {
        (void)memset(&one, 0x5A, sizeof(one));

        if (plat_stack_task(unknown[i], &one) || (one.peak_bytes != 0x5A5A5A5AU)) {
            s_query_unknown++;
        }
    }
}

/* The calling task's entry of the stack report; its peak, and its configured size. */
static uint32_t own_peak(const char *name, uint32_t *configured)
{
    plat_stack_info_t report[8];
    const size_t count = plat_stack_report(report, sizeof(report) / sizeof(report[0]));
    uint32_t peak = 0U;

    for (size_t i = 0U; i < count; i++) {
        if (strcmp(report[i].name, name) == 0) {
            peak = report[i].peak_bytes;
            *configured = report[i].configured_bytes;
        }
    }

    return peak;
}

/* A frame of KNOWN_FRAME bytes, every one written: the depth the high-water mark must see. */
static __attribute__((noinline)) uint8_t known_frame(void)
{
    volatile uint8_t frame[KNOWN_FRAME];

    for (uint32_t i = 0U; i < KNOWN_FRAME; i++) {
        frame[i] = (uint8_t)i;
    }
    return frame[0];
}

static void deep_task(void *argument)
{
    (void)argument;
    plat_task_enter("deep");
    s_deep_before = own_peak("deep", &s_deep_configured);
    s_sink = known_frame();
    s_deep_after = own_peak("deep", &s_deep_configured);
    check_query("deep");
    xTaskNotifyGive(s_control);
    vTaskSuspend(NULL);
}

static void check_stack(void)
{
    (void)xTaskCreateStatic(deep_task, "deep", DEEP_STACK, NULL, DEEP_PRIORITY, s_deep_stack,
                            &s_deep_tcb);
    (void)ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    LOG_INF(TAG, "stack: %lu-byte frame: peak before %lu, after %lu, of %lu bytes",
            (unsigned long)KNOWN_FRAME, (unsigned long)s_deep_before, (unsigned long)s_deep_after,
            (unsigned long)s_deep_configured);
    LOG_INF(TAG, "stack: query of %lu tasks, %lu differ from the report, %lu unknown names found",
            (unsigned long)s_query_tasks, (unsigned long)s_query_differ,
            (unsigned long)s_query_unknown);
}

/* ------------------------------------------------------------------------ STACK_OVERFLOW */
/* The task's stack with a guard below it, in one object, so that the overflow lands in memory
 * of this test (the guard) and nowhere else. No code names the guard: it is only the room the
 * overflowing frame runs into. */
static struct {
    /* cppcheck-suppress unusedStructMember */
    StackType_t guard[OVERFLOW_GUARD];
    StackType_t stack[OVERFLOW_STACK];
} s_overflow;
static StaticTask_t s_overflow_tcb;

/* A frame larger than the whole stack: it runs through the stack's last 16 bytes, which the
 * kernel checks at every switch (configCHECK_FOR_STACK_OVERFLOW 2), into the guard. */
static __attribute__((noinline)) uint8_t overflowing_frame(void)
{
    volatile uint8_t frame[OVERFLOW_FRAME];

    for (uint32_t i = 0U; i < OVERFLOW_FRAME; i++) {
        frame[i] = 0x5AU;
    }
    return frame[0];
}

static void overflow_task(void *argument)
{
    (void)argument;
    plat_task_enter("overflow");
    s_sink = overflowing_frame();
    /* The switch finds the broken stack. */
    taskYIELD();
    LOG_ERR(TAG, "FAILED: the overflow was not found at the switch");
    vTaskSuspend(NULL);
}

/* ------------------------------------------------------------------------- control task */
static StackType_t s_control_stack[CONTROL_STACK];
static StaticTask_t s_control_tcb;
static volatile bool s_false;   /* false, unknown to the compiler */
static void *volatile s_memory; /* keeps the allocations */

/* The line that names the step a start ends with, left in the ring: the drain is held off at
 * the NVIC first, so only the fatal path's flush can send it (see the top of this file). The
 * wait for one tick first: the tick's handlers then certainly ran on the main stack after it was
 * painted (the first plat_task_enter()), which the MSP's peak in the stack report must show;
 * without the drain, nothing else of these starts runs on the main stack. */
static void announce(const char *step)
{
    vTaskDelay(1U);
    NVIC_ICER0 = NVIC_BIT_UART0_TX;
    cm3_barrier();
    LOG_INF(TAG, "next: %s", step);
}

static void control_task(void *argument)
{
    (void)argument;
    plat_task_enter("control");

    switch (s_start) {
    case 1U:
        check_time();
        check_time_masked();
        check_critical();
        check_log();
        check_contention();
        check_stack();
        LOG_INF(TAG, "checks done");
        vTaskDelay(pdMS_TO_TICKS(100U)); /* the drain sends them all */
        announce("configASSERT(false)");
        configASSERT(s_false);
        break;
    case 2U:
        announce("a task whose frame is larger than its stack");
        (void)xTaskCreateStatic(overflow_task, "overflow", OVERFLOW_STACK, NULL, DEEP_PRIORITY,
                                s_overflow.stack, &s_overflow_tcb);
        break;
    case 3U:
        announce("pvPortMalloc() of more than the heap");
        s_memory = pvPortMalloc(2U * configTOTAL_HEAP_SIZE);
        break;
    case 4U:
        announce("malloc(), newlib's heap");
        s_memory = malloc(64U);
        break;
    case 5U:
        announce("an undefined instruction");
        __builtin_trap();
        break;
    default:
        LOG_INF(TAG, "done: each reason was read by the next start");
        break;
    }

    if (s_start < STARTS) {
        LOG_ERR(TAG, "FAILED: start %lu did not reset", (unsigned long)s_start);
    }
    vTaskSuspend(NULL);
}

/* plat_reset()'s report: what the log ring holds, then the stack report, as the node's. */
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

    const retained_info_t *const retained = cm3_retained_info();
    const uint32_t index = retained->resets;

    s_start = index + 1U;
    if (index < STARTS) {
        LOG_INF(TAG, "start %lu of %lu: reset cause %s, expected %s", (unsigned long)s_start,
                (unsigned long)STARTS, retained_reason_name(retained->cause),
                retained_reason_name(EXPECTED_CAUSE[index]));
        if (retained->cause != EXPECTED_CAUSE[index]) {
            LOG_ERR(TAG, "FAILED: start %lu read %s", (unsigned long)s_start,
                    retained_reason_name(retained->cause));
        }
    } else {
        LOG_ERR(TAG, "FAILED: start %lu, after the last step (reset cause %s)",
                (unsigned long)s_start, retained_reason_name(retained->cause));
        s_start = STARTS;
    }

    s_control = xTaskCreateStatic(control_task, "control", CONTROL_STACK, NULL, CONTROL_PRIORITY,
                                  s_control_stack, &s_control_tcb);
    cm3_stack_scheduler_starts();
    vTaskStartScheduler();
    plat_assert_failed(__FILE__, __LINE__);
}
