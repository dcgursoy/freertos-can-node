/* SPDX-License-Identifier: MIT */
/*
 * Test payloads of the Cortex-M3 build: small images that the bootloader (fcn_boot_cm3) starts
 * from a slot like a build of the node, for the boot scenarios of tests/target. One source,
 * built once per kind and per slot (PAYLOAD_<KIND>, PAYLOAD_SLOT 0 for A or 1 for B, linked with
 * platform/cm3/ld/image_a.ld or image_b.ld); each ELF becomes a raw payload with objcopy, which
 * fcn_tools.image packs for IMAGE_TARGET_MPS2_AN385.
 *
 * Every kind opens the retained cell as an image does (taking the reset reason and the hand-off)
 * and logs on UART0, polled:
 *   payload <kind> (linked for slot <X>): entry VTOR 0x........ MSP 0x........ PRIMASK n CONTROL n
 *   payload <kind>: build <id>
 *   payload <kind>: hand-off slot <X> <trial|confirmed> attempt n, image a.b.c, event <NAME>;
 *   reset cause <REASON>
 * or "payload <kind>: no hand-off; reset cause <REASON>". Every kind carries the tree's build id
 * (platform/common/build_id.h) and logs it, so that a run that starts a payload (bench/target.py's
 * W3 and its QEMU figure) ties what the payload's console shows to the tree. Then:
 *
 *   GOOD     a trial confirms itself (lib/boot's boot_confirm() on the flash, as the node does
 *            after its health window): "payload good: confirmed slot <X>: <status>". Then it
 *            keeps the watchdog the bootloader armed kicked and logs "payload good: running"
 *            once, forever: the harness ends the run (QMP quit or a kill, a power-off).
 *   RESET    plat_reset(PLAT_RESET_REQUESTED): the next start reports REQUESTED.
 *   FAULT    an undefined instruction: UsageFault, the fault handler's FATAL line,
 *            PLAT_RESET_IMAGE_FAULT.
 *   HANG     interrupts masked (cpsid i), a spin, no kick: the bootloader's watchdog expires,
 *            its NMI (which PRIMASK does not mask) records PLAT_RESET_WATCHDOG and resets.
 *   NMIHANG  as HANG, with an NMI handler of its own that hangs too: the watchdog's second
 *            expiry resets the system with no reason written, so the next start reads the
 *            reason this start left in the cell, POWER_ON (the documented limit, cm3_retained.h).
 *   LOOP     bench/target.py's one QEMU figure (never a figure of the node): a loop of a known
 *            number of instructions, LOOP_ITERATIONS times "subs; bne" (2 instructions each, the
 *            last bne falling through), counted against timer 0 (25 MHz, 40 ns a count), done
 *            LOOP_REPEATS times, each logged as "payload loop: <n> instructions in <c> counts
 *            of timer 0", then "payload loop: done". Then, as GOOD, it keeps the watchdog
 *            kicked until the harness ends the run. QEMU runs without -icount: timer 0
 *            follows the host's clock, so the figure is how fast QEMU ran guest code on this
 *            host, which is why no time of the node is a figure.
 *
 * Test code, like the rest of tests/: out of the MISRA scope.
 */
#include <stdbool.h>
#include <stdint.h>

#include "boot/boot.h"
#include "boot_common.h"
#include "build_id.h"
#include "cm3_cpu.h"
#include "cm3_flash.h"
#include "cm3_log.h"
#include "cm3_retained.h"
#include "cm3_startup.h"
#include "cm3_time.h"
#include "log/log.h"
#include "plat_wdg.h"
#include "platform.h"
#include "retained_cell.h"

#if defined(PAYLOAD_GOOD)
#define KIND "good"
#elif defined(PAYLOAD_RESET)
#define KIND "reset"
#elif defined(PAYLOAD_FAULT)
#define KIND "fault"
#elif defined(PAYLOAD_HANG)
#define KIND "hang"
#elif defined(PAYLOAD_NMIHANG)
#define KIND "nmihang"
#elif defined(PAYLOAD_LOOP)
#define KIND "loop"
#else
#error "define one PAYLOAD_<KIND>: GOOD, RESET, FAULT, HANG, NMIHANG or LOOP"
#endif

#ifndef PAYLOAD_SLOT
#error "PAYLOAD_SLOT is 0 (linked for slot A) or 1 (slot B)"
#endif

static const char TAG[] = "payload";

#if defined(PAYLOAD_NMIHANG)
/* The watchdog's first expiry: hang here as well, so that its second expiry resets the system
 * with nothing written into the cell. */
void NMI_Handler(void);

void NMI_Handler(void)
{
    for (;;) {
        /* no reason written, no reset requested */
    }
}
#endif

#if defined(PAYLOAD_GOOD) || defined(PAYLOAD_LOOP)
/* Keep the bootloader's watchdog from expiring: plat_wdg_start() takes it over (500 ms, as the
 * node's), and a kick every 100 ms. In the LOOP payload count_loops() has already taken it over
 * with the same 500 ms, so this start is refused and changes nothing (plat_wdg.h). */
_Noreturn static void run(void)
{
    (void)plat_wdg_start(500U);
    LOG_INF(TAG, "payload " KIND ": running");

    for (;;) {
        plat_wdg_kick();
        cm3_time_wait_ns(100000000U);
    }
}
#endif

#if defined(PAYLOAD_LOOP)
/* The loop's size: 2 x 20,000,000 instructions take some tens of milliseconds in QEMU (map 1
 * measured about 1,800 instructions per virtual microsecond), far below the 500 ms watchdog that
 * is kicked between two of them, and timer 0 counts tens of thousands of times meanwhile. */
#define LOOP_ITERATIONS                 20000000U
#define LOOP_INSTRUCTIONS_PER_ITERATION 2U
#define LOOP_REPEATS                    5U

/* One loop of LOOP_ITERATIONS x "subs; bne": the counts of timer 0 it took. The loop is in
 * assembly so that its instructions are exactly these two, whatever the compiler's flags. */
static uint32_t counted_loop(void)
{
    uint32_t remaining = LOOP_ITERATIONS;
    const uint64_t start = cm3_time_counts();

    __asm__ volatile("1:\n\tsubs %0, %0, #1\n\tbne 1b" : "+r"(remaining) : : "cc");

    return (uint32_t)(cm3_time_counts() - start);
}

static void count_loops(void)
{
    (void)plat_wdg_start(500U);

    for (uint32_t i = 0U; i < LOOP_REPEATS; i++) {
        plat_wdg_kick();
        const uint32_t counts = counted_loop();

        LOG_INF(TAG, "payload " KIND ": %lu instructions in %lu counts of timer 0",
                (unsigned long)(LOOP_ITERATIONS * LOOP_INSTRUCTIONS_PER_ITERATION),
                (unsigned long)counts);
    }
    LOG_INF(TAG, "payload " KIND ": done");
}
#endif

#if defined(PAYLOAD_GOOD)
/* A trial confirms itself, as the node does after its health window. */
static void confirm(const plat_boot_handoff_t *handoff)
{
    static boot_t s_boot;
    boot_config_t config;
    boot_status_t status = BOOT_E_FLASH;

    if (cm3_flash_open(cm3_time_wait_ns)) {
        boot_common_config(&config, plat_flash_layout(), plat_flash_device(), NULL);
        status = boot_init(&s_boot, &config);

        if (status == BOOT_OK) {
            status = boot_confirm(&s_boot, handoff->slot);
        }
    }

    LOG_INF(TAG, "payload " KIND ": confirmed slot %s: %s", boot_common_slot_name(handoff->slot),
            boot_status_name(status));
}
#endif

int main(void)
{
    const cm3_entry_state_t *const entry = cm3_startup_entry();
    plat_boot_handoff_t handoff;
    char version[BOOT_COMMON_VERSION_TEXT];

    /* The cell first, as an image opens it: the reason and the hand-off are taken. */
    cm3_retained_open(false);
    cm3_time_start(true);
    cm3_log_start_polled(LOG_LEVEL_INFO);

    LOG_INF(TAG,
            "payload " KIND " (linked for slot %s): entry VTOR 0x%08lx MSP 0x%08lx PRIMASK %lu "
            "CONTROL %lu",
            boot_common_slot_name((uint8_t)PAYLOAD_SLOT), (unsigned long)entry->vtor,
            (unsigned long)entry->msp, (unsigned long)entry->primask,
            (unsigned long)entry->control);
    LOG_INF(TAG, "payload " KIND ": build %s", fcn_build_id);

    const bool have_handoff = plat_boot_handoff(&handoff);

    if (have_handoff) {
        LOG_INF(
            TAG,
            "payload " KIND ": hand-off slot %s %s attempt %u, image %s, event %s; reset "
            "cause %s",
            boot_common_slot_name(handoff.slot),
            (handoff.mode == PLAT_BOOT_TRIAL) ? "trial" : "confirmed",
            (unsigned int)handoff.attempt, boot_common_version_text(handoff.image_version, version),
            boot_event_name((boot_event_t)handoff.event), retained_reason_name(plat_reset_cause()));
    } else {
        LOG_INF(TAG, "payload " KIND ": no hand-off; reset cause %s",
                retained_reason_name(plat_reset_cause()));
    }

#if defined(PAYLOAD_GOOD)
    if (have_handoff && (handoff.mode == PLAT_BOOT_TRIAL)) {
        confirm(&handoff);
    }
    run();
#elif defined(PAYLOAD_LOOP)
    count_loops();
    run();
#elif defined(PAYLOAD_RESET)
    plat_reset(PLAT_RESET_REQUESTED);
#elif defined(PAYLOAD_FAULT)
    LOG_INF(TAG, "payload " KIND ": an undefined instruction");
    __builtin_trap();
#else
    LOG_INF(TAG, "payload " KIND ": interrupts masked, spinning, the watchdog not kicked");
    (void)cm3_irq_save();
    for (;;) {
        /* the watchdog the bootloader armed expires */
    }
#endif
}
