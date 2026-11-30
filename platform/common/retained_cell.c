/* SPDX-License-Identifier: MIT */
/*
 * The retained-RAM cell as data: retained_cell.h says what each function does, plat_retained.h
 * what the cell holds. Moved without a change from platform/posix/posix_retained.c, which keeps
 * only the file that stands in for RAM on the host.
 */
#include "retained_cell.h"

#include <stddef.h>
#include <string.h>

#include "crc/crc.h"

/* Word 1 of a hand-off: its fields' places (plat_retained.h, THE HAND-OFF). */
#define HANDOFF_SLOT_SHIFT    0U
#define HANDOFF_MODE_SHIFT    8U
#define HANDOFF_ATTEMPT_SHIFT 16U
#define HANDOFF_EVENT_SHIFT   24U
/* Word 3. */
#define HANDOFF_EVENT_SLOT_SHIFT  0U
#define HANDOFF_WRITE_ERROR_SHIFT 8U
#define HANDOFF_BYTE              0xFFU
/* The largest boot_status_t of lib/boot (BOOT_E_POWER_LOST), the bound of a write error. */
#define HANDOFF_WRITE_ERROR_MAX 10U

_Static_assert(PLAT_RETAINED_RESERVED_WORDS == 4U, "the hand-off takes the four reserved words");

void retained_info_no_cell(retained_info_t *info)
{
    *info = (retained_info_t){.open = false,
                              .cause = PLAT_RESET_POWER_ON,
                              .resets = 0U,
                              .verdict = "no cell",
                              .handoff_verdict = "none",
                              .have_handoff = false};
}

void retained_handoff_encode(const plat_boot_handoff_t *handoff,
                             uint32_t words[PLAT_RETAINED_RESERVED_WORDS])
{
    words[0] = PLAT_HANDOFF_MAGIC;
    words[1] = ((uint32_t)handoff->slot << HANDOFF_SLOT_SHIFT) |
               ((uint32_t)handoff->mode << HANDOFF_MODE_SHIFT) |
               ((uint32_t)handoff->attempt << HANDOFF_ATTEMPT_SHIFT) |
               ((uint32_t)handoff->event << HANDOFF_EVENT_SHIFT);
    words[2] = handoff->image_version;
    words[3] = ((uint32_t)handoff->event_slot << HANDOFF_EVENT_SLOT_SHIFT) |
               ((uint32_t)handoff->select_write_error << HANDOFF_WRITE_ERROR_SHIFT);
}

static bool handoff_event_known(uint32_t event)
{
    return (event == (uint32_t)PLAT_BOOT_EVENT_NONE) ||
           (event == (uint32_t)PLAT_BOOT_EVENT_ADOPT) ||
           (event == (uint32_t)PLAT_BOOT_EVENT_ROLLBACK) ||
           (event == (uint32_t)PLAT_BOOT_EVENT_REJECT) ||
           (event == (uint32_t)PLAT_BOOT_EVENT_FALLBACK);
}

/* The rules of THE HAND-OFF for decoded fields. */
static bool handoff_valid(uint32_t slot, uint32_t mode, uint32_t attempt, uint32_t event,
                          uint32_t event_slot, uint32_t write_error)
{
    const bool trial = (mode == (uint32_t)PLAT_BOOT_TRIAL);
    const bool confirmed = (mode == (uint32_t)PLAT_BOOT_CONFIRMED);
    const bool attempt_ok = (trial && (attempt >= 1U) && (attempt <= PLAT_HANDOFF_MAX_ATTEMPT)) ||
                            (!trial && (attempt == 0U));
    const bool event_ok = handoff_event_known(event) && ((event == (uint32_t)PLAT_BOOT_EVENT_NONE)
                                                             ? (event_slot == PLAT_HANDOFF_NO_SLOT)
                                                             : (event_slot < 2U));

    return (slot < 2U) && (trial || confirmed) && attempt_ok && event_ok &&
           (write_error <= HANDOFF_WRITE_ERROR_MAX);
}

const char *retained_handoff_decode(const uint32_t words[PLAT_RETAINED_RESERVED_WORDS],
                                    plat_boot_handoff_t *out)
{
    const char *verdict = "none";

    if (words[0] == PLAT_HANDOFF_MAGIC) {
        const uint32_t slot = (words[1] >> HANDOFF_SLOT_SHIFT) & HANDOFF_BYTE;
        const uint32_t mode = (words[1] >> HANDOFF_MODE_SHIFT) & HANDOFF_BYTE;
        const uint32_t attempt = (words[1] >> HANDOFF_ATTEMPT_SHIFT) & HANDOFF_BYTE;
        const uint32_t event = (words[1] >> HANDOFF_EVENT_SHIFT) & HANDOFF_BYTE;
        const uint32_t event_slot = (words[3] >> HANDOFF_EVENT_SLOT_SHIFT) & HANDOFF_BYTE;
        const uint32_t write_error = (words[3] >> HANDOFF_WRITE_ERROR_SHIFT) & HANDOFF_BYTE;
        const bool rest_zero = (words[3] >> 16U) == 0U;

        verdict = "invalid";

        if (rest_zero && handoff_valid(slot, mode, attempt, event, event_slot, write_error)) {
            out->slot = (uint8_t)slot;
            out->mode = (mode == (uint32_t)PLAT_BOOT_TRIAL) ? PLAT_BOOT_TRIAL : PLAT_BOOT_CONFIRMED;
            out->attempt = (uint8_t)attempt;
            out->image_version = words[2];
            out->event = (plat_boot_event_t)event;
            out->event_slot = (uint8_t)event_slot;
            out->select_write_error = (uint8_t)write_error;
            verdict = "taken";
        }
    }

    return verdict;
}

bool retained_reason_recorded(uint32_t reason)
{
    bool recorded = false;

    switch (reason) {
    case (uint32_t)PLAT_RESET_REQUESTED:
    case (uint32_t)PLAT_RESET_WATCHDOG:
    case (uint32_t)PLAT_RESET_IMAGE_FAULT:
    case (uint32_t)PLAT_RESET_ASSERT:
    case (uint32_t)PLAT_RESET_STACK_OVERFLOW:
    case (uint32_t)PLAT_RESET_MALLOC_FAILED:
        recorded = true;
        break;
    default:
        recorded = false;
        break;
    }

    return recorded;
}

bool retained_reason_valid(plat_reset_reason_t reason)
{
    return retained_reason_recorded((uint32_t)reason) || (reason == PLAT_RESET_POWER_LOSS);
}

const char *retained_reason_name(plat_reset_reason_t reason)
{
    const char *name;

    switch (reason) {
    case PLAT_RESET_POWER_ON:
        name = "POWER_ON";
        break;
    case PLAT_RESET_REQUESTED:
        name = "REQUESTED";
        break;
    case PLAT_RESET_WATCHDOG:
        name = "WATCHDOG";
        break;
    case PLAT_RESET_POWER_LOSS:
        name = "POWER_LOSS";
        break;
    case PLAT_RESET_IMAGE_FAULT:
        name = "IMAGE_FAULT";
        break;
    case PLAT_RESET_ASSERT:
        name = "ASSERT";
        break;
    case PLAT_RESET_STACK_OVERFLOW:
        name = "STACK_OVERFLOW";
        break;
    case PLAT_RESET_MALLOC_FAILED:
        name = "MALLOC_FAILED";
        break;
    default:
        name = "unknown"; /* a value outside the enumeration, from damaged memory */
        break;
    }

    return name;
}

uint32_t retained_cell_crc(const plat_retained_cell_t *cell)
{
    /* The CRC covers the members before it, which are all the bytes before it (no padding:
     * plat_retained.h checks the offsets). */
    return crc32_compute((const uint8_t *)cell, offsetof(plat_retained_cell_t, crc));
}

const char *retained_cell_judge(const plat_retained_cell_t *cell)
{
    const char *verdict = NULL;

    if (cell->magic != PLAT_RETAINED_MAGIC) {
        verdict = "magic";
    } else if ((cell->version != PLAT_RETAINED_VERSION) ||
               (cell->size != (uint16_t)sizeof(*cell))) {
        verdict = "version";
    } else if (cell->crc != retained_cell_crc(cell)) {
        verdict = "crc";
    } else if (cell->reset_reason == (uint32_t)PLAT_RESET_POWER_ON) {
        verdict = "no reset";
    } else if (!retained_reason_recorded(cell->reset_reason)) {
        verdict = "reason";
    } else {
        verdict = NULL;
    }

    return verdict;
}

void retained_cell_seal(plat_retained_cell_t *cell)
{
    cell->crc = retained_cell_crc(cell);
}

void retained_cell_initialise(plat_retained_cell_t *cell)
{
    (void)memset(cell, 0, sizeof(*cell));
    cell->magic = PLAT_RETAINED_MAGIC;
    cell->version = (uint16_t)PLAT_RETAINED_VERSION;
    cell->size = (uint16_t)sizeof(*cell);
    cell->reset_reason = (uint32_t)PLAT_RESET_POWER_ON;
    retained_cell_seal(cell);
}

/* A cell whose magic, version, size and CRC are right, whatever its reason says. */
static bool intact(const char *verdict)
{
    return (verdict == NULL) || (strcmp(verdict, "no reset") == 0) ||
           (strcmp(verdict, "reason") == 0);
}

/* Take the hand-off out of an intact cell: decode it into `info` and, if word 0 was the magic
 * (a hand-off, valid or not), zero the four words. The caller seals the cell. */
static void take_handoff(plat_retained_cell_t *cell, retained_info_t *info)
{
    plat_boot_handoff_t handoff;
    const char *verdict = retained_handoff_decode(cell->reserved, &handoff);

    info->handoff_verdict = verdict;
    info->have_handoff = (strcmp(verdict, "taken") == 0);

    if (info->have_handoff) {
        info->handoff = handoff;
    }

    if (strcmp(verdict, "none") != 0) {
        (void)memset(cell->reserved, 0, sizeof(cell->reserved));
    }
}

void retained_cell_open(plat_retained_cell_t *cell, const char *found, bool keep_reason,
                        retained_info_t *info)
{
    const char *verdict = (found != NULL) ? found : retained_cell_judge(cell);

    retained_info_no_cell(info);
    info->open = true;

    /* The hand-off first, whatever the reason: a bootloader that started the image after
     * power-on wrote it into a cell that records no reset. */
    if ((found == NULL) && intact(verdict)) {
        take_handoff(cell, info);
    }

    if (verdict == NULL) {
        /* A reset: report its reason once, and keep the count and the reserved words (but for a
         * hand-off, taken above). The bootloader leaves the reason for the image. */
        info->cause = (plat_reset_reason_t)cell->reset_reason;
        info->resets = cell->resets;
        info->verdict = "reset";

        if (!keep_reason) {
            cell->reset_reason = (uint32_t)PLAT_RESET_POWER_ON;
        }

        retained_cell_seal(cell);
    } else {
        info->verdict = verdict;
        retained_cell_initialise(cell);
    }
}

bool retained_cell_set_handoff(plat_retained_cell_t *cell, const plat_boot_handoff_t *handoff)
{
    bool written = false;

    if (handoff != NULL) {
        uint32_t words[PLAT_RETAINED_RESERVED_WORDS];
        plat_boot_handoff_t check;

        retained_handoff_encode(handoff, words);

        /* Only a hand-off the image will take: what the encoding made of it must decode. */
        if (strcmp(retained_handoff_decode(words, &check), "taken") == 0) {
            (void)memcpy(cell->reserved, words, sizeof(words));
            retained_cell_seal(cell);
            written = true;
        }
    }

    return written;
}

void retained_cell_clear_handoff(plat_retained_cell_t *cell)
{
    /* What take_handoff() removes: four words whose first is the magic. */
    if (cell->reserved[0] == PLAT_HANDOFF_MAGIC) {
        (void)memset(cell->reserved, 0, sizeof(cell->reserved));
        retained_cell_seal(cell);
    }
}

void retained_cell_note_reset(plat_retained_cell_t *cell, plat_reset_reason_t reason)
{
    if (reason == PLAT_RESET_POWER_LOSS) {
        (void)memset(cell, 0, sizeof(*cell)); /* RAM does not survive a loss of supply */
    } else {
        cell->reset_reason = (uint32_t)reason;
        cell->resets++;
        retained_cell_seal(cell);
    }
}
