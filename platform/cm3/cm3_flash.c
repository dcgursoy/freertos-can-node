/* SPDX-License-Identifier: MIT */
#include "cm3_flash.h"

#include <stddef.h>

#include "cm3_startup.h"
#include "flash/nor.h"
#include "flash_table.h"
#include "image/image.h"

/* The host's modelled times (posix_flash.h): a W25Q128JV's typical page program and sector
 * erase. */
#define PAGE_PROGRAM_NS 400000U
#define SECTOR_ERASE_NS 45000000U

static const plat_flash_layout_t LAYOUT = {
    .geometry = {.size = FLASH_TABLE_SIZE,
                 .sector_size = FLASH_TABLE_SECTOR_SIZE,
                 .page_size = FLASH_TABLE_PAGE_SIZE,
                 .unit_size = FLASH_TABLE_UNIT_SIZE},
    .meta = {.offset = FLASH_TABLE_META_OFFSET, .size = FLASH_TABLE_META_SIZE},
    .slot = {{.offset = FLASH_TABLE_SLOT_A, .size = FLASH_TABLE_SLOT_SIZE},
             {.offset = FLASH_TABLE_SLOT_B, .size = FLASH_TABLE_SLOT_SIZE}},
    .image_target = IMAGE_TARGET_MPS2_AN385,
};

static const bootimg_entry_map_t MAP = {
    .cpu_base = CM3_FLASH_CPU_BASE,
    .ram_start = CM3_RAM_START,
    .stack_limit = CM3_RETAINED_ADDR,
};

static nor_t s_nor;
static uint32_t s_erase_counts[FLASH_TABLE_SECTOR_COUNT];
static cm3_flash_wait_fn s_wait;
static flash_dev_t s_dev;
static bool s_open;

const plat_flash_layout_t *plat_flash_layout(void)
{
    return &LAYOUT;
}

const bootimg_entry_map_t *cm3_flash_entry_map(void)
{
    return &MAP;
}

const flash_dev_t *plat_flash_device(void)
{
    return s_open ? &s_dev : NULL;
}

/* ------------------------------------------------------------------ the device over the PSRAM */

static flash_status_t dev_read(void *ctx, uint32_t addr, uint8_t *dst, uint32_t len)
{
    (void)ctx;
    return nor_read(&s_nor, addr, dst, len);
}

static flash_status_t dev_program(void *ctx, uint32_t addr, const uint8_t *src, uint32_t len)
{
    const flash_status_t status = nor_program(&s_nor, addr, src, len);

    (void)ctx;
    s_wait(nor_last_duration_ns(&s_nor));
    return status;
}

static flash_status_t dev_erase(void *ctx, uint32_t addr)
{
    const flash_status_t status = nor_erase(&s_nor, addr);

    (void)ctx;
    s_wait(nor_last_duration_ns(&s_nor));
    return status;
}

bool cm3_flash_open(cm3_flash_wait_fn wait)
{
    bool ok = false;

    if (wait != NULL) {
        const nor_config_t config = {
            .geometry = LAYOUT.geometry,
            .timing = {.page_program_ns = PAGE_PROGRAM_NS, .sector_erase_ns = SECTOR_ERASE_NS},
            /* The PSRAM: a fixed address, which only a conversion of the integer reaches. */
            /* NOLINTNEXTLINE(performance-no-int-to-ptr) */
            .memory = (uint8_t *)CM3_FLASH_CPU_BASE,
            .erase_counts = s_erase_counts};

        s_wait = wait;
        ok = nor_init(&s_nor, &config);

        if (ok) {
            s_dev.geometry = LAYOUT.geometry;
            s_dev.ctx = NULL;
            s_dev.read = dev_read;
            s_dev.program = dev_program;
            s_dev.erase = dev_erase;
            s_open = true;
        }
    }

    return ok;
}

/* -------------------------------------------------------------------------------- the guard */

/* [addr, addr + len) lies inside the allowed area. */
static bool allowed(const cm3_flash_guard_t *guard, uint32_t addr, uint32_t len)
{
    return (addr >= guard->allowed.offset) && (len <= guard->allowed.size) &&
           ((addr - guard->allowed.offset) <= (guard->allowed.size - len));
}

static flash_status_t guard_read(void *ctx, uint32_t addr, uint8_t *dst, uint32_t len)
{
    const cm3_flash_guard_t *const guard = (const cm3_flash_guard_t *)ctx;

    return guard->inner->read(guard->inner->ctx, addr, dst, len);
}

static flash_status_t guard_program(void *ctx, uint32_t addr, const uint8_t *src, uint32_t len)
{
    cm3_flash_guard_t *const guard = (cm3_flash_guard_t *)ctx;
    flash_status_t status = FLASH_E_RANGE;

    if (allowed(guard, addr, len)) {
        status = guard->inner->program(guard->inner->ctx, addr, src, len);
    } else {
        guard->refused++;
    }

    return status;
}

static flash_status_t guard_erase(void *ctx, uint32_t addr)
{
    cm3_flash_guard_t *const guard = (cm3_flash_guard_t *)ctx;
    flash_status_t status = FLASH_E_RANGE;

    if (allowed(guard, addr, guard->inner->geometry.sector_size)) {
        status = guard->inner->erase(guard->inner->ctx, addr);
    } else {
        guard->refused++;
    }

    return status;
}

const flash_dev_t *cm3_flash_guard_init(cm3_flash_guard_t *guard, const flash_dev_t *inner,
                                        plat_flash_area_t allowed_area)
{
    const flash_dev_t *dev = NULL;

    if ((guard != NULL) && (inner != NULL) && (allowed_area.size != 0U) &&
        (allowed_area.offset < inner->geometry.size) &&
        (allowed_area.size <= (inner->geometry.size - allowed_area.offset))) {
        guard->inner = inner;
        guard->allowed = allowed_area;
        guard->refused = 0U;
        guard->dev.geometry = inner->geometry;
        guard->dev.ctx = guard;
        guard->dev.read = guard_read;
        guard->dev.program = guard_program;
        guard->dev.erase = guard_erase;
        dev = &guard->dev;
    }

    return dev;
}

uint32_t cm3_flash_guard_refused(const cm3_flash_guard_t *guard)
{
    return (guard != NULL) ? guard->refused : 0U;
}
