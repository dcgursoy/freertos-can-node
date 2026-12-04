/* SPDX-License-Identifier: MIT */
/*
 * fcn_boot_cm3, the bootloader of the Cortex-M3 build: it decides which image to start, tells
 * the image what it decided, and jumps to it. QEMU loads it into BOOT at 0x0 (ld/boot.ld) and
 * restores it at every reset, so it cannot be changed: it stands for a write-protected boot
 * sector. It runs at every start, with no interrupt enabled, and logs to UART0 (polled).
 *
 * WHAT IT DOES, in the order of docs/target.md's Boot and jump (the host's fcn_boot,
 * platform/posix/boot_main.c, does steps 2 to 8 the same way and with the same log lines):
 *   1. The reset handler (cm3_startup.c): VTOR 0x0, .data, .bss, the 8 KiB stack painted.
 *   2. The retained cell (cm3_retained.h), opened keeping the reset reason for the image: a cell
 *      that is not valid is a power-on; a hand-off an earlier start left in it is cleared.
 *   3. Timer 0 (polled) and UART0; the log's first lines: the start with the reset cause, and the
 *      build id.
 *   4. The flash: lib/flash's NOR model over the PSRAM (cm3_flash.h), behind the write guard,
 *      which lets programs and erases reach the metadata only.
 *   5. lib/boot's select, with lib/image's validation and lib/bootimg's vector-table check behind
 *      it (cm3_validator.h), for IMAGE_TARGET_MPS2_AN385; the metadata and the selection logged,
 *      and after a REJECT or a FALLBACK the refused slot's own verdict (bad_vector_table:reset,
 *      bad_digest, ...). Wherever the bootloader halts, its last line says so.
 *   6. Nothing bootable: a line with each slot's verdict and the stack peak, the watchdog left
 *      unarmed, WFI forever (a power-off ends it: the harness's kill).
 *   7. The jump check (bootimg_entry.h, a to e): the header read back, its target, size and
 *      version, the id compared with the one select validated, the vector table again, and the
 *      guard's count of refused writes. A failure is unreachable unless the flash changed: a
 *      TRIAL then resets with PLAT_RESET_IMAGE_FAULT (its attempt is used, so its attempts run
 *      out), the CONFIRMED image is logged and the bootloader halts.
 *   8. The hand-off into the cell (plat_retained.h, THE HAND-OFF), the last write before the
 *      jump.
 *   9. The jump line and the stack peak, then UART0 drained.
 *  10. The switch (cm3_jump.h).
 *
 * The payload's digest is not computed again before the jump: the guard proves that nothing
 * wrote the slots since select validated them (cm3_flash.h, THE WRITE GUARD).
 *
 * FAULT INJECTION. The real bootloader never fails step 7, so the target tests also build it
 * with one fault each (tests/cm3/CMakeLists.txt, fcn_boot_cm3_fault_*.elf), to reach its
 * response to a failed check: FCN_CM3_FAULT_SLOT_WRITE programs the selected slot through the
 * device lib/boot was given, after select, as a bug of lib/boot's would; the guard must refuse it
 * and check e must then refuse the jump. FCN_CM3_FAULT_NO_SELECT_TABLE is cm3_validator.c's. Such
 * a build says so in its first line ("fault-injection build"), which the link contract checks
 * fcn_boot_cm3.elf does not hold.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "boot/boot.h"
#include "boot_common.h"
#include "bootimg/bootimg_entry.h"
#include "build_id.h"
#include "cm3_cpu.h"
#include "cm3_flash.h"
#include "cm3_jump.h"
#include "cm3_log.h"
#include "cm3_retained.h"
#include "cm3_startup.h"
#include "cm3_time.h"
#include "cm3_uart.h"
#include "cm3_validator.h"
#include "image/image.h"
#include "log/log.h"
#include "platform.h"
#include "retained_cell.h"

#ifndef FCN_VERSION
#define FCN_VERSION "unknown"
#endif

static const char TAG[] = "boot";

static boot_t s_boot;
static cm3_validator_t s_validator;
static cm3_flash_guard_t s_guard;

/* The stack peak line, before the bootloader stops or jumps. */
static void log_stack_peak(void)
{
    LOG_INF(TAG, "stack peak %lu of %lu bytes", (unsigned long)cm3_msp_peak_bytes(),
            (unsigned long)cm3_msp_size_bytes());
}

/* Nothing more to do: the watchdog stays unarmed, nothing is enabled to wake the CPU, a power-off
 * (the harness kills QEMU) ends it. */
_Noreturn static void halt(void)
{
    /* The last line: a test that sees it knows that this start ends here, with no reset. */
    LOG_INF(TAG, "halted until a power-off");
    cm3_uart_drain(UART0_BASE);
    (void)cm3_irq_save();

    for (;;) {
        cm3_wfi();
    }
}

/* Steps 7 to 10 for the slot select chose. */
_Noreturn static void jump(const boot_selection_t *sel, const flash_dev_t *dev)
{
    bootimg_entry_t entry = {0};
    /* Step 7: the jump check (cm3_validator.h); on success `entry` holds the table to switch
     * to. */
    const bootimg_entry_status_t status =
        cm3_validator_check_jump(&s_validator, sel, dev, cm3_flash_guard_refused(&s_guard), &entry);

    if (status != BOOTIMG_ENTRY_OK) {
        LOG_ERR(TAG, "jump refused: slot %s fails the check before the jump: %s",
                boot_common_slot_name(sel->slot), bootimg_entry_status_name(status));
        log_stack_peak();

        if (sel->trial) {
            /* Its attempt is counted already: the trial runs out of attempts. */
            plat_reset(PLAT_RESET_IMAGE_FAULT);
        }
        halt();
    }

    plat_boot_handoff_t handoff;

    boot_common_handoff(sel, &handoff);

    if (!cm3_retained_set_handoff(&handoff)) {
        LOG_WRN(TAG, "the hand-off breaks its rules and was not written");
    }

    LOG_INF(TAG,
            "jump: slot %s at 0x%06lx, payload %lu bytes, table 0x%08lx, stack 0x%08lx, reset "
            "0x%08lx",
            boot_common_slot_name(sel->slot), (unsigned long)sel->addr,
            (unsigned long)entry.payload_size, (unsigned long)entry.table,
            (unsigned long)entry.stack, (unsigned long)entry.reset);
    /* A line of its own: with the one above it would pass LOG_LINE_MAX and be cut. */
    LOG_INF(TAG, "jump: flash not written since the validation (the write guard refused %lu)",
            (unsigned long)cm3_flash_guard_refused(&s_guard));
    log_stack_peak();
    cm3_uart_drain(UART0_BASE);
    cm3_jump(entry.table, entry.stack, entry.reset);
}

/* Steps 4 to 10. */
_Noreturn static void boot(void)
{
    const plat_flash_layout_t *const layout = plat_flash_layout();
    boot_validator_t validator;
    boot_config_t config;
    boot_selection_t sel;

    if (!cm3_flash_open(cm3_time_wait_ns)) {
        LOG_ERR(TAG, "the flash cannot be set up");
        halt();
    }

    const flash_dev_t *const dev =
        cm3_flash_guard_init(&s_guard, plat_flash_device(), layout->meta);

    LOG_INF(TAG,
            "flash: NOR model over PSRAM at 0x%08lx, %lu bytes; programs and erases outside the "
            "metadata refused",
            (unsigned long)CM3_FLASH_CPU_BASE, (unsigned long)layout->geometry.size);

    (void)cm3_validator_init(&s_validator, layout, cm3_flash_entry_map(), &validator);
    boot_common_config(&config, layout, dev, &validator);

    if (boot_init(&s_boot, &config) != BOOT_OK) {
        LOG_ERR(TAG, "lib/boot refuses the platform's flash layout");
        halt();
    }

    boot_common_log_metadata(&s_boot);

    const boot_status_t status = boot_select(&s_boot, &sel);

    if (status == BOOT_E_NOTHING_BOOTABLE) {
        boot_common_log_selection(&sel);
        LOG_ERR(TAG, "nothing bootable: slot A %s, slot B %s, and the metadata allow neither",
                cm3_validator_slot_verdict(dev, layout, cm3_flash_entry_map(), 0U),
                cm3_validator_slot_verdict(dev, layout, cm3_flash_entry_map(), 1U));
        log_stack_peak();
        halt();
    }

    if (status != BOOT_OK) {
        LOG_ERR(TAG, "select failed: %s (last validation: %s, vector table: %s)",
                boot_status_name(status), image_status_name(bootimg_status(&s_validator.image)),
                bootimg_entry_status_name(cm3_validator_entry_status(&s_validator)));
        log_stack_peak();
        halt();
    }

    boot_common_log_selection(&sel);

    if ((sel.event == BOOT_EVENT_REJECT) || (sel.event == BOOT_EVENT_FALLBACK)) {
        /* Why the image was refused, as the slot reads on its own: lib/image's verdict or the
         * vector table's ("ok": a valid image, but not the one its record names). The event's
         * slot is the trial's for REJECT, the one fallen back to for FALLBACK (boot.h). */
        uint8_t refused = sel.event_slot;

        if (sel.event == BOOT_EVENT_FALLBACK) {
            refused = (sel.event_slot == 0U) ? 1U : 0U;
        }

        LOG_WRN(TAG, "select: the image in slot %s: %s", boot_common_slot_name(refused),
                cm3_validator_slot_verdict(dev, layout, cm3_flash_entry_map(), refused));
    }

#ifdef FCN_CM3_FAULT_SLOT_WRITE
    {
        /* The fault (see FAULT INJECTION): 8 zero bytes over the slot's last unit, erased in
         * every test image, through the device lib/boot holds, the one a bug of its would use. */
        static const uint8_t zeros[8] = {0};
        const uint32_t at = (sel.addr + sel.size) - (uint32_t)sizeof(zeros);
        const flash_status_t written =
            config.dev->program(config.dev->ctx, at, zeros, (uint32_t)sizeof(zeros));

        LOG_WRN(TAG, "fault injection: a program at 0x%06lx through lib/boot's device: %s",
                (unsigned long)at, (written == FLASH_OK) ? "done" : "refused");
    }
#endif

    jump(&sel, dev);
}

int main(void)
{
    /* Step 2: the cell first, before anything could record a reset. */
    cm3_retained_open(true);

    /* Step 3. */
    cm3_time_start(true);
    cm3_log_start_polled(LOG_LEVEL_INFO);

    const retained_info_t *const retained = cm3_retained_info();

    LOG_INF(TAG,
            "fcn_boot %s starting: reset cause %s (retained cell: %s, %lu resets since "
            "power-on)",
            FCN_VERSION, retained_reason_name(retained->cause), retained->verdict,
            (unsigned long)retained->resets);
    LOG_INF(TAG, "build %s", fcn_build_id);
#if defined(FCN_CM3_FAULT_SLOT_WRITE)
    LOG_WRN(TAG, "fault-injection build: a slot written after select (tests only)");
#elif defined(FCN_CM3_FAULT_NO_SELECT_TABLE)
    LOG_WRN(TAG, "fault-injection build: no vector-table step at select (tests only)");
#else
    /* the bootloader */
#endif

    boot();
}
