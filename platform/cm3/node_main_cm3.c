/* SPDX-License-Identifier: MIT */
/*
 * The node's entry point on the Cortex-M3 of QEMU's mps2-an385: the target's counterpart of
 * platform/posix/node_main.c. It brings the board up in the host's order (the retained cell,
 * the flash, the time base, the log, the sensor front end, CAN), starts the application with
 * run_seconds 0 (the node never stops on the target: there is nothing to stop it, and
 * plat_end_scheduler() asserts) and starts the scheduler, which does not return.
 *
 * One set of objects is linked twice, for slot A (ld/image_a.ld) and for slot B (image_b.ld);
 * the code is not position-independent. Which slot an image is linked for follows from where its
 * vector table lies (cm3_vector_table()), so the objects need no define per slot. The node
 * asserts that the bootloader's hand-off names that slot: an image started from the other slot
 * would run code linked for addresses that hold something else.
 *
 * The console (UART0) shows, before the scheduler starts and polled:
 *   [...] I main: fcn_node <version> starting (FreeRTOS <kernel version>)
 *   [...] I main: build <build id>
 *   [...] I main: linked for slot <X>: vector table 0x........, entry VTOR 0x........ MSP
 *                 0x........ PRIMASK n CONTROL n
 *   [...] I main: reset cause <REASON> (retained cell: <verdict>, <n> resets since power-on)
 *   [...] I main: hand-off slot <X> <trial|confirmed> attempt n, image a.b.c, event <EVENT>
 *   [...] I main: CAN: lib/can's controller model at 500 kbit/s, the wire on UART1
 *   [...] I main: scheduler starting
 * and from then on the application's lines through the log ring (cm3_log.h). Before every reset
 * plat_reset() sends what UART1's ring still holds (cm3_can.h, AT A RESET), then prints what the
 * log ring still holds, the stack report (cm3_stack.h), four lines of counts (reset_report())
 * and "reset: <REASON>". (A fault or the watchdog's NMI resets through cm3_reset.c's exception
 * path, which prints what the log ring still holds and then its FATAL line, but no stack report:
 * cm3_reset.h says why.)
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "task.h"

#include "app.h"
#include "boot/boot.h"
#include "boot_common.h"
#include "build_id.h"
#include "can/can_txq.h"
#include "cm3_can.h"
#include "cm3_flash.h"
#include "cm3_log.h"
#include "cm3_regs.h"
#include "cm3_reset.h"
#include "cm3_retained.h"
#include "cm3_stack.h"
#include "cm3_startup.h"
#include "cm3_text.h"
#include "cm3_time.h"
#include "image/image.h"
#include "log/log.h"
#include "plat_flash.h"
#include "platform.h"
#include "retained_cell.h"

#ifndef FCN_VERSION
#define FCN_VERSION "unknown"
#endif

static const char TAG[] = "main";

/* The modelled bus's bit rate as the start line gives it. */
static const uint32_t CAN_KBIT_S = CM3_CAN_BITRATE / 1000U;

/* Where the transmit queue keeps a cyclic slot's counters (can_txq.h: produced, sent,
 * superseded, pending), for the target tests. On the host the statistics the node takes at its
 * stop say how many values of each message it sent and how many it replaced before they went
 * out; the node on the target never stops. So tests/target/test_node_cm3.py stops the CPU and
 * reads the counters out of RAM, from the queue of app/can_io.c (the ELF's symbol s_queue), and
 * this table says where they lie in it, in bytes: the slot counters' offset in the queue, one
 * slot's size, then the offsets of produced, sent, superseded and pending in it. No code reads
 * it, so the link names it (-Wl,--undefined, platform/cm3/CMakeLists.txt), which keeps it from
 * --gc-sections; hence external linkage. */
extern const uint32_t fcn_txq_layout[6];
const uint32_t fcn_txq_layout[6] = {
    (uint32_t)offsetof(can_txq_t, slot_stats),
    (uint32_t)sizeof(can_txq_slot_stats_t),
    (uint32_t)offsetof(can_txq_slot_stats_t, produced),
    (uint32_t)offsetof(can_txq_slot_stats_t, sent),
    (uint32_t)offsetof(can_txq_slot_stats_t, superseded),
    (uint32_t)offsetof(can_txq_slot_stats_t, pending),
};

/* Timer 0's wrap (IRQ 8, CM3_PRIO_TIMER0): above every critical section, no kernel call. */
void TIMER0_Handler(void);

void TIMER0_Handler(void)
{
    cm3_time_wrap_handler();
}

/* A flash operation waits as a driver of a serial NOR waits for its part's busy flag: it looks
 * once per tick and blocks its task in between, so that the tasks below it run (as
 * platform/posix/node_main.c does). Before the scheduler runs there is no task to block: it
 * waits busy. */
static void flash_wait(uint32_t ns)
{
    if (xTaskGetSchedulerState() == taskSCHEDULER_NOT_STARTED) {
        cm3_time_wait_ns(ns);
    } else {
        const uint64_t deadline = plat_time_ns() + ns;

        while (plat_time_ns() < deadline) {
            vTaskDelay(1U);
        }
    }
}

/* plat_reset()'s report, polled and without the C library (interrupts are masked, the caller
 * may be a handler): first what UART1's ring still holds (cm3_can.h, AT A RESET: the 51 01 of
 * an ECUReset may be in it), then what the log ring still holds, every stack's peak, and four
 * lines of counts, the log ring's and the heap's, the CAN controller's, its link's and the
 * controller model's (four, so that each fits a cm3_text_t's CM3_TEXT_MAX characters with every
 * count at ten digits):
 *   "counts: log <lines> lines, <dropped> dropped, ring peak <bytes> of 4096 bytes; heap free
 *    <bytes>, minimum ever <bytes> of <total> bytes"
 *   "counts: can <done> done, <aborted> aborted, <refused> refused, mirror <dropped> dropped"
 *   "counts: link <packets> received, <bad> bad; wire at reset <bytes> drained, <bytes> cut"
 *   "can model: tx <frames>, tx_failed <attempts>, late_resyncs <n>, state changes <n>, passes
 *    <n>, timer <n>"
 * heap_4 sets up its heap at the first pvPortMalloc(): until then (the node allocates every
 * object statically) both heap figures read 0. tests/target/test_link_cm3.py and
 * test_update_cm3.py read the lines of the CAN controller and its link after an ECUReset, and
 * test_link_cm3.py the model's. */
static void reset_report(plat_reset_reason_t reason)
{
    cm3_log_stats_t log;
    cm3_can_stats_t can;
    cm3_text_t line;

    (void)reason;
    /* UART1 first: its bytes may hold an answer a tester waits for; the console holds text. */
    cm3_can_flush_bounded();
    cm3_log_panic();
    cm3_stack_print_report();

    cm3_log_stats(&log);
    cm3_can_stats(&can);
    cm3_text_init(&line);
    cm3_text_put(&line, "counts: log ");
    cm3_text_put_u32(&line, log.lines);
    cm3_text_put(&line, " lines, ");
    cm3_text_put_u32(&line, log.dropped);
    cm3_text_put(&line, " dropped, ring peak ");
    cm3_text_put_u32(&line, log.peak_bytes);
    cm3_text_put(&line, " of ");
    cm3_text_put_u32(&line, CM3_LOG_RING_BYTES);
    cm3_text_put(&line, " bytes; heap free ");
    cm3_text_put_u32(&line, (uint32_t)xPortGetFreeHeapSize());
    cm3_text_put(&line, ", minimum ever ");
    cm3_text_put_u32(&line, (uint32_t)xPortGetMinimumEverFreeHeapSize());
    cm3_text_put(&line, " of ");
    cm3_text_put_u32(&line, configTOTAL_HEAP_SIZE);
    cm3_text_put(&line, " bytes");
    cm3_text_write(&line);

    cm3_text_init(&line);
    cm3_text_put(&line, "counts: can ");
    cm3_text_put_u32(&line, can.tx_done);
    cm3_text_put(&line, " done, ");
    cm3_text_put_u32(&line, can.tx_aborted);
    cm3_text_put(&line, " aborted, ");
    cm3_text_put_u32(&line, can.tx_refused);
    cm3_text_put(&line, " refused, mirror ");
    cm3_text_put_u32(&line, can.mirror_dropped);
    cm3_text_put(&line, " dropped");
    cm3_text_write(&line);

    cm3_text_init(&line);
    cm3_text_put(&line, "counts: link ");
    cm3_text_put_u32(&line, can.link_rx_packets);
    cm3_text_put(&line, " received, ");
    cm3_text_put_u32(&line, can.link_bad);
    cm3_text_put(&line, " bad; wire at reset ");
    cm3_text_put_u32(&line, can.wire_tx_drained_at_reset);
    cm3_text_put(&line, " drained, ");
    cm3_text_put_u32(&line, can.wire_tx_cut_at_reset);
    cm3_text_put(&line, " cut");
    cm3_text_write(&line);

    cm3_text_init(&line);
    cm3_text_put(&line, "can model: tx ");
    cm3_text_put_u32(&line, can.model_tx_frames);
    cm3_text_put(&line, ", tx_failed ");
    cm3_text_put_u32(&line, can.tx_attempts_failed);
    cm3_text_put(&line, ", late_resyncs ");
    cm3_text_put_u32(&line, can.late_resyncs);
    cm3_text_put(&line, ", state changes ");
    cm3_text_put_u32(&line, can.state_changes);
    cm3_text_put(&line, ", passes ");
    cm3_text_put_u32(&line, can.passes);
    cm3_text_put(&line, ", timer ");
    cm3_text_put_u32(&line, can.timer_wakeups);
    cm3_text_write(&line);
}

/* The slot whose payload starts with this image's vector table; PLAT_FLASH_SLOTS if none. */
static uint8_t linked_slot(void)
{
    const plat_flash_layout_t *const layout = plat_flash_layout();
    const uint32_t table = cm3_vector_table();
    uint8_t slot = (uint8_t)PLAT_FLASH_SLOTS;

    for (uint8_t i = 0U; i < (uint8_t)PLAT_FLASH_SLOTS; i++) {
        if (table == (CM3_FLASH_CPU_BASE + layout->slot[i].offset + IMAGE_HEADER_SIZE)) {
            slot = i;
        }
    }

    return slot;
}

static void log_start(uint8_t slot)
{
    const cm3_entry_state_t *const entry = cm3_startup_entry();
    const retained_info_t *const retained = cm3_retained_info();
    plat_boot_handoff_t handoff;
    char version[BOOT_COMMON_VERSION_TEXT];

    LOG_INF(TAG, "fcn_node %s starting (FreeRTOS %s)", FCN_VERSION, tskKERNEL_VERSION_NUMBER);
    LOG_INF(TAG, "build %s", fcn_build_id);
    LOG_INF(TAG,
            "linked for slot %s: vector table 0x%08lx, entry VTOR 0x%08lx MSP 0x%08lx "
            "PRIMASK %lu CONTROL %lu",
            boot_common_slot_name(slot), (unsigned long)cm3_vector_table(),
            (unsigned long)entry->vtor, (unsigned long)entry->msp, (unsigned long)entry->primask,
            (unsigned long)entry->control);
    LOG_INF(TAG, "reset cause %s (retained cell: %s, %lu resets since power-on)",
            retained_reason_name(retained->cause), retained->verdict,
            (unsigned long)retained->resets);

    if (plat_boot_handoff(&handoff)) {
        LOG_INF(TAG, "hand-off slot %s %s attempt %u, image %s, event %s",
                boot_common_slot_name(handoff.slot),
                (handoff.mode == PLAT_BOOT_TRIAL) ? "trial" : "confirmed",
                (unsigned int)handoff.attempt,
                boot_common_version_text(handoff.image_version, version),
                boot_event_name((boot_event_t)handoff.event));
        /* Code linked for one slot cannot run from the other. */
        configASSERT(handoff.slot == slot);
    } else {
        LOG_INF(TAG, "hand-off: %s", retained->handoff_verdict);
    }
}

int main(void)
{
    const app_config_t config = {.run_seconds = 0U, .confirm_periods = 0U};
    const uint8_t slot = linked_slot();

    /* The retained cell first, as on the host: the reason and the hand-off are taken before
     * anything could record a reset. */
    cm3_retained_open(false);
    cm3_reset_set_report(reset_report);

    const bool flash_open = cm3_flash_open(flash_wait);

    cm3_time_start(false);
    NVIC_IPR(TIMER0_IRQ) = (uint8_t)CM3_PRIO_TIMER0;
    NVIC_ICPR0 = NVIC_BIT_TIMER0;
    NVIC_ISER0 = NVIC_BIT_TIMER0;

    cm3_log_start_ring(LOG_LEVEL_INFO);
    log_start(slot);
    /* An image is linked for one slot, and the flash is the PSRAM: neither can fail. */
    configASSERT(slot < (uint8_t)PLAT_FLASH_SLOTS);
    configASSERT(flash_open);

    /* The sensor front end needs no start (cm3_sensor.c). */
    cm3_can_start();
    LOG_INF(TAG, "CAN: lib/can's controller model at %lu kbit/s, the wire on UART1",
            (unsigned long)CAN_KBIT_S);

    app_start(&config);
    LOG_INF(TAG, "scheduler starting");
    cm3_stack_scheduler_starts();
    vTaskStartScheduler();

    /* vTaskStartScheduler() returns only if the idle task could not be created. */
    plat_assert_failed(__FILE__, __LINE__);
}
