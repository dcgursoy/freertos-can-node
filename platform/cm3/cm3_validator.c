/* SPDX-License-Identifier: MIT */
#include "cm3_validator.h"

#include <stddef.h>
#include <string.h>

#include "boot_common.h"

/* Where a check stands. */
#define PHASE_IDLE  0U /* never started: steps answer INVALID */
#define PHASE_IMAGE 1U /* lib/bootimg's steps */
#define PHASE_TABLE 2U /* lib/bootimg accepted the slot: the table is next */
#define PHASE_DONE  3U

/* The slot index of device address `addr`, or PLAT_FLASH_SLOTS for none. */
static uint32_t slot_of(const plat_flash_layout_t *layout, uint32_t addr)
{
    uint32_t slot = PLAT_FLASH_SLOTS;

    for (uint32_t i = 0U; i < PLAT_FLASH_SLOTS; i++) {
        if (layout->slot[i].offset == addr) {
            slot = i;
        }
    }

    return slot;
}

static void finish(cm3_validator_t *v, boot_check_t result)
{
    const uint32_t slot = slot_of(v->layout, v->addr);

    v->result = result;
    v->phase = (uint8_t)PHASE_DONE;

    if (slot < PLAT_FLASH_SLOTS) {
        v->valid[slot] = result == BOOT_CHECK_VALID;
        if (result == BOOT_CHECK_VALID) {
            (void)memcpy(v->id[slot], v->info.id, sizeof(v->id[slot]));
        }
    }
}

static void validator_start(void *ctx, const flash_dev_t *dev, uint32_t addr, uint32_t len)
{
    cm3_validator_t *const v = (cm3_validator_t *)ctx;

    v->inner.start(v->inner.ctx, dev, addr, len);
    v->dev = dev;
    v->addr = addr;
    v->entry_status = BOOTIMG_ENTRY_OK;
    v->phase = (uint8_t)PHASE_IMAGE;
}

/* The vector-table step, for a slot lib/bootimg accepted. */
static boot_check_t step_table(cm3_validator_t *v)
{
    image_header_t header;
    boot_check_t result = BOOT_CHECK_INVALID;

    if (bootimg_header(&v->image, &header)) {
        v->entry_status =
            bootimg_entry_check_slot(v->dev, v->addr, header.payload_size, v->map, NULL);

        if (v->entry_status == BOOTIMG_ENTRY_OK) {
            result = BOOT_CHECK_VALID;
        } else if (v->entry_status == BOOTIMG_ENTRY_E_FLASH) {
            result = BOOT_CHECK_ERROR;
        } else {
            /* the table cannot be started */
        }
    }

    return result;
}

static boot_check_t validator_step(void *ctx, boot_image_info_t *info)
{
    cm3_validator_t *const v = (cm3_validator_t *)ctx;
    boot_check_t result = BOOT_CHECK_INVALID;

    if (v->phase == (uint8_t)PHASE_IMAGE) {
        result = v->inner.step(v->inner.ctx, &v->info);

        if (result == BOOT_CHECK_VALID) {
            /* the table in the next step */
            v->phase = (uint8_t)PHASE_TABLE;
            result = BOOT_CHECK_BUSY;
        } else if (result != BOOT_CHECK_BUSY) {
            finish(v, result);
        } else {
            /* more of lib/bootimg's steps */
        }
    } else if (v->phase == (uint8_t)PHASE_TABLE) {
        result = step_table(v);
#ifdef FCN_CM3_FAULT_NO_SELECT_TABLE
        /* The fault-injection bootloader without this step (boot_main_cm3.c, FAULT INJECTION):
         * a table it refuses passes, so that only the jump check stands between such an image
         * and the jump. Never in fcn_boot_cm3.elf. */
        if (result == BOOT_CHECK_INVALID) {
            result = BOOT_CHECK_VALID;
        }
#endif
        finish(v, result);
    } else if (v->phase == (uint8_t)PHASE_DONE) {
        result = v->result;
    } else {
        /* never started */
    }

    if (result == BOOT_CHECK_VALID) {
        *info = v->info;
    }

    return result;
}

bool cm3_validator_init(cm3_validator_t *v, const plat_flash_layout_t *layout,
                        const bootimg_entry_map_t *map, boot_validator_t *out)
{
    const bool ok = (v != NULL) && (layout != NULL) && (map != NULL) && (out != NULL);

    if (ok) {
        (void)memset(v, 0, sizeof(*v));
        (void)bootimg_init(&v->image, layout->image_target, &v->inner);
        v->layout = layout;
        v->map = map;
        v->phase = (uint8_t)PHASE_IDLE;
        v->result = BOOT_CHECK_INVALID;
        v->entry_status = BOOTIMG_ENTRY_OK;
        out->ctx = v;
        out->start = validator_start;
        out->step = validator_step;
    }

    return ok;
}

bool cm3_validator_id(const cm3_validator_t *v, uint32_t addr, uint8_t id[BOOT_IMAGE_ID_SIZE])
{
    bool found = false;

    if ((v != NULL) && (id != NULL) && (v->layout != NULL)) {
        const uint32_t slot = slot_of(v->layout, addr);

        if ((slot < PLAT_FLASH_SLOTS) && v->valid[slot]) {
            (void)memcpy(id, v->id[slot], BOOT_IMAGE_ID_SIZE);
            found = true;
        }
    }

    return found;
}

bootimg_entry_status_t cm3_validator_check_jump(const cm3_validator_t *v,
                                                const boot_selection_t *sel, const flash_dev_t *dev,
                                                uint32_t refused_writes, bootimg_entry_t *out)
{
    uint8_t id[BOOT_IMAGE_ID_SIZE];
    bootimg_entry_status_t status = BOOTIMG_ENTRY_E_ARG;

    if ((v != NULL) && (sel != NULL) && (dev != NULL) && (v->layout != NULL)) {
        status = BOOTIMG_ENTRY_E_ID;

        if (cm3_validator_id(v, sel->addr, id)) {
            const bootimg_entry_jump_t in = {.dev = dev,
                                             .slot_addr = sel->addr,
                                             .slot_size = sel->size,
                                             .target = v->layout->image_target,
                                             .version = sel->version,
                                             .validated_id = id,
                                             .written_outside_meta = refused_writes != 0U};

            status = bootimg_entry_check_jump(&in, v->map, out);
        }
    }

    return status;
}

bootimg_entry_status_t cm3_validator_entry_status(const cm3_validator_t *v)
{
    return (v != NULL) ? v->entry_status : BOOTIMG_ENTRY_E_ARG;
}

const char *cm3_validator_slot_verdict(const flash_dev_t *dev, const plat_flash_layout_t *layout,
                                       const bootimg_entry_map_t *map, uint8_t slot)
{
    /* The table's refusals, as one word each for the log. */
    static const char *const table_verdicts[] = {
        "ok",
        "bad_vector_table:bad_argument",
        "bad_vector_table:flash_error",
        "bad_vector_table:table_align",
        "bad_vector_table:payload_size",
        "bad_vector_table:stack",
        "bad_vector_table:reset",
        "bad_vector_table:handler",
        "bad_vector_table:vector",
    };
    const char *verdict = boot_common_slot_verdict(dev, layout, slot);

    if ((strcmp(verdict, "ok") == 0) && (slot < PLAT_FLASH_SLOTS)) {
        image_header_t header;
        const uint32_t addr = layout->slot[slot].offset;

        if (image_validate(dev, addr, layout->slot[slot].size, layout->image_target, &header) ==
            IMAGE_OK) {
            const bootimg_entry_status_t status =
                bootimg_entry_check_slot(dev, addr, header.payload_size, map, NULL);

            if ((uint32_t)status < (uint32_t)(sizeof(table_verdicts) / sizeof(table_verdicts[0]))) {
                verdict = table_verdicts[status];
            }
        }
    }

    return verdict;
}
