/* SPDX-License-Identifier: MIT */
/*
 * What every bootloader shares; boot_common.h says what each function does. Moved without a
 * change from platform/posix/boot_host.c (the configuration, the hand-off, the version text and
 * the slot names) and boot_main.c (the lines of the log), with two differences: the target the
 * slots are validated for is the layout's, where the host's bootloader named IMAGE_TARGET_HOST,
 * which is what the host's layout gives; and the version text is written digit by digit instead
 * of with snprintf(), which MISRA's rule 21.6 leaves to lib/log alone. The text is the same
 * (tests/unit/test_boot_common.c compares the two).
 */
#include "boot_common.h"

#include <stdbool.h>
#include <stddef.h>
#include <string.h>

#include "image/image.h"
#include "log/log.h"

/* The hand-off carries lib/boot's values as they are: the events a select writes, the slot
 * numbers and "no slot", the attempts, and a status of lib/boot in one byte. */
_Static_assert((int)BOOT_EVENT_NONE == (int)PLAT_BOOT_EVENT_NONE, "event NONE");
_Static_assert((int)BOOT_EVENT_ADOPT == (int)PLAT_BOOT_EVENT_ADOPT, "event ADOPT");
_Static_assert((int)BOOT_EVENT_ROLLBACK == (int)PLAT_BOOT_EVENT_ROLLBACK, "event ROLLBACK");
_Static_assert((int)BOOT_EVENT_REJECT == (int)PLAT_BOOT_EVENT_REJECT, "event REJECT");
_Static_assert((int)BOOT_EVENT_FALLBACK == (int)PLAT_BOOT_EVENT_FALLBACK, "event FALLBACK");
_Static_assert(BOOT_NO_SLOT == PLAT_HANDOFF_NO_SLOT, "no slot");
_Static_assert(BOOT_MAX_ATTEMPTS == PLAT_HANDOFF_MAX_ATTEMPT, "the attempts of a trial");
_Static_assert(BOOT_SLOTS == PLAT_FLASH_SLOTS, "two slots");
_Static_assert((int)BOOT_E_POWER_LOST == 10, "a status of lib/boot fits the hand-off's byte");

static const char TAG[] = "boot";

void boot_common_config(boot_config_t *out, const plat_flash_layout_t *layout,
                        const flash_dev_t *dev, const boot_validator_t *validator)
{
    (void)memset(out, 0, sizeof(*out));
    out->dev = dev;
    out->meta_addr = layout->meta.offset;
    out->meta_sectors = layout->meta.size / layout->geometry.sector_size;

    for (uint32_t s = 0U; s < BOOT_SLOTS; s++) {
        out->slot[s].addr = layout->slot[s].offset;
        out->slot[s].size = layout->slot[s].size;
    }

    if (validator != NULL) {
        out->validator = *validator;
    }
}

void boot_common_handoff(const boot_selection_t *sel, plat_boot_handoff_t *out)
{
    (void)memset(out, 0, sizeof(*out));
    out->slot = sel->slot;
    out->mode = sel->trial ? PLAT_BOOT_TRIAL : PLAT_BOOT_CONFIRMED;
    out->attempt = sel->trial ? sel->attempt : 0U;
    out->image_version = sel->version;
    out->event = (plat_boot_event_t)sel->event;
    out->event_slot = sel->event_slot;
    out->select_write_error = (uint8_t)sel->write_status;
}

/* `value` in decimal, without leading zeros, into `text` from index `at` on; returns the index
 * after its last digit. A uint16_t has at most five digits, which the caller has room for. */
static size_t put_decimal(char *text, size_t at, uint16_t value)
{
    static const char DIGITS[] = "0123456789";
    char reversed[5];
    size_t count = 0U;
    size_t end = at;
    uint32_t rest = value;

    do {
        reversed[count] = DIGITS[rest % 10U];
        count++;
        rest /= 10U;
    } while (rest != 0U);

    while (count > 0U) {
        count--;
        text[end] = reversed[count];
        end++;
    }

    return end;
}

const char *boot_common_version_text(uint32_t version, char *text)
{
    /* At most "255.255.65535": 13 characters and the terminating zero, BOOT_COMMON_VERSION_TEXT. */
    size_t end = put_decimal(text, 0U, image_version_major(version));

    text[end] = '.';
    end = put_decimal(text, end + 1U, image_version_minor(version));
    text[end] = '.';
    end = put_decimal(text, end + 1U, image_version_patch(version));
    text[end] = '\0';
    return text;
}

const char *boot_common_slot_name(uint8_t slot)
{
    static const char *const names[BOOT_SLOTS] = {"A", "B"};

    return (slot < BOOT_SLOTS) ? names[slot] : "none";
}

const char *boot_common_slot_verdict(const flash_dev_t *dev, const plat_flash_layout_t *layout,
                                     uint8_t slot)
{
    image_header_t header;

    return image_status_name(image_validate(dev, layout->slot[slot].offset, layout->slot[slot].size,
                                            layout->image_target, &header));
}

/* The recorded version of a slot, or "-" for a state that names no image (EMPTY, WRITING). */
static const char *recorded_version(const boot_slot_info_t *slot, char *text)
{
    const bool image = (slot->state != BOOT_SLOT_EMPTY) && (slot->state != BOOT_SLOT_WRITING);

    return image ? boot_common_version_text(slot->version, text) : "-";
}

void boot_common_log_metadata(boot_t *b)
{
    boot_description_t d;
    char va[BOOT_COMMON_VERSION_TEXT];
    char vb[BOOT_COMMON_VERSION_TEXT];

    if (boot_describe(b, &d) != BOOT_OK) {
        LOG_WRN(TAG, "metadata: cannot be read");
    } else if (!d.have_record) {
        LOG_INF(TAG, "metadata: factory state (no valid record in %lu entries used)",
                (unsigned long)d.entries_used);
    } else {
        LOG_INF(TAG,
                "metadata: record %lu (%s of slot %s) of %lu valid, slot A %s %s, slot B %s %s, "
                "trial attempts used %u of %u",
                (unsigned long)d.seq, boot_event_name(d.event), boot_common_slot_name(d.event_slot),
                (unsigned long)d.records_valid, boot_slot_state_name(d.slot[0].state),
                recorded_version(&d.slot[0], va), boot_slot_state_name(d.slot[1].state),
                recorded_version(&d.slot[1], vb), (unsigned int)d.attempts_used,
                (unsigned int)BOOT_MAX_ATTEMPTS);
    }
}

void boot_common_log_selection(const boot_selection_t *sel)
{
    char version[BOOT_COMMON_VERSION_TEXT];

    switch (sel->event) {
    case BOOT_EVENT_ADOPT:
        LOG_INF(TAG, "select: adopted the image in slot %s as the confirmed one (factory state)",
                boot_common_slot_name(sel->event_slot));
        break;
    case BOOT_EVENT_ROLLBACK:
        LOG_WRN(TAG,
                "select: rolled back: the trial in slot %s used its %u attempts without "
                "confirming itself and is rejected",
                boot_common_slot_name(sel->event_slot), (unsigned int)BOOT_MAX_ATTEMPTS);
        break;
    case BOOT_EVENT_REJECT:
        LOG_WRN(TAG, "select: rolled back: the trial in slot %s does not validate and is rejected",
                boot_common_slot_name(sel->event_slot));
        break;
    case BOOT_EVENT_FALLBACK:
        /* The event's slot is the one fallen back to (boot.h): the image that does not validate
         * is in the other one. */
        LOG_WRN(TAG,
                "select: fell back: the confirmed image in slot %s does not validate; the one "
                "before it, in slot %s, is confirmed again",
                boot_common_slot_name((sel->event_slot == 0U) ? 1U : 0U),
                boot_common_slot_name(sel->event_slot));
        break;
    default:
        break;
    }

    if (sel->write_status != BOOT_OK) {
        LOG_WRN(TAG, "select: its write failed (%s): the confirmed image is started",
                boot_status_name(sel->write_status));
    }

    if (sel->trial) {
        LOG_INF(TAG, "select: slot %s as a trial, attempt %u of %u, image %s",
                boot_common_slot_name(sel->slot), (unsigned int)sel->attempt,
                (unsigned int)BOOT_MAX_ATTEMPTS, boot_common_version_text(sel->version, version));
    } else {
        LOG_INF(TAG, "select: slot %s, the confirmed image, image %s",
                boot_common_slot_name(sel->slot), boot_common_version_text(sel->version, version));
    }
}
