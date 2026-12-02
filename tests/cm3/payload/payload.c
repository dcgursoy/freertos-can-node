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
 *   payload <kind>: hand-off slot <X> <trial|confirmed> attempt n, image a.b.c, event <NAME>;
 *   reset cause <REASON>
 * or "payload <kind>: no hand-off; reset cause <REASON>". Then:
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
 *
 * Test code, like the rest of tests/: out of the MISRA scope.
 */
#include <stdbool.h>
#include <stdint.h>

#include "boot/boot.h"
#include "boot_common.h"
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
#else
#error "define one of PAYLOAD_GOOD, PAYLOAD_RESET, PAYLOAD_FAULT, PAYLOAD_HANG, PAYLOAD_NMIHANG"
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

/* Keep the bootloader's watchdog from expiring: plat_wdg_start() takes it over (500 ms, as the
 * node's), and a kick every 100 ms. */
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
