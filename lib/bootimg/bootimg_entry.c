/* SPDX-License-Identifier: MIT */
#include "bootimg/bootimg_entry.h"

#include <stddef.h>
#include <string.h>

#include "bootimg/bootimg.h"
#include "image/image.h"

/* Table words with a fixed meaning (bootimg_entry.h, THE VECTOR TABLE). */
#define WORD_STACK     0U
#define WORD_RESET     1U
#define WORD_NMI       2U
#define WORD_HARDFAULT 3U

/* A handler address `word` (Thumb bit set) points into the payload's code: after the table
 * at `table` and before the end of the payload. Written without an addition that could wrap. */
static bool in_code(uint32_t word, uint32_t table, uint32_t payload_size)
{
    bool inside = false;

    if ((word & 1U) != 0U) {
        const uint32_t address = word & ~1U;

        if (address >= table) {
            const uint32_t offset = address - table;

            inside = (offset >= BOOTIMG_ENTRY_TABLE_SIZE) && (offset < payload_size);
        }
    }

    return inside;
}

/* The little-endian word at bytes[at]. */
static uint32_t le32(const uint8_t *bytes, uint32_t at)
{
    return (uint32_t)bytes[at] | ((uint32_t)bytes[at + 1U] << 8U) |
           ((uint32_t)bytes[at + 2U] << 16U) | ((uint32_t)bytes[at + 3U] << 24U);
}

/* Checks 6 of the list: every word from the NMI on is 0 or a handler in the code. */
static bool vectors_valid(const uint32_t words[BOOTIMG_ENTRY_TABLE_WORDS], uint32_t table,
                          uint32_t payload_size)
{
    bool valid = true;

    for (uint32_t i = WORD_NMI; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
        if ((words[i] != 0U) && !in_code(words[i], table, payload_size)) {
            valid = false;
        }
    }

    return valid;
}

bootimg_entry_status_t bootimg_entry_check_table(const uint32_t words[BOOTIMG_ENTRY_TABLE_WORDS],
                                                 uint32_t table, uint32_t payload_size,
                                                 const bootimg_entry_map_t *map,
                                                 bootimg_entry_t *out)
{
    bootimg_entry_status_t status = BOOTIMG_ENTRY_OK;

    if ((words == NULL) || (map == NULL)) {
        status = BOOTIMG_ENTRY_E_ARG;
    } else {
        const uint32_t stack = words[WORD_STACK];
        const uint32_t reset = words[WORD_RESET];

        if (out != NULL) {
            out->table = table;
            out->stack = stack;
            out->reset = reset;
            out->payload_size = payload_size;
        }

        if ((table % BOOTIMG_ENTRY_TABLE_ALIGN) != 0U) {
            status = BOOTIMG_ENTRY_E_TABLE_ALIGN;
        } else if (payload_size <= BOOTIMG_ENTRY_TABLE_SIZE) {
            status = BOOTIMG_ENTRY_E_PAYLOAD_SIZE;
        } else if (((stack % 8U) != 0U) || (stack <= map->ram_start) ||
                   (stack > map->stack_limit)) {
            status = BOOTIMG_ENTRY_E_STACK;
        } else if (!in_code(reset, table, payload_size)) {
            status = BOOTIMG_ENTRY_E_RESET;
        } else if ((words[WORD_NMI] == 0U) || (words[WORD_HARDFAULT] == 0U)) {
            status = BOOTIMG_ENTRY_E_HANDLER;
        } else if (!vectors_valid(words, table, payload_size)) {
            status = BOOTIMG_ENTRY_E_VECTOR;
        } else {
            /* every check passed */
        }
    }

    return status;
}

/* The device can be read at [addr, addr + len): inside it, without wrapping. */
static bool inside_device(const flash_dev_t *dev, uint32_t addr, uint32_t len)
{
    return (dev->read != NULL) && (addr < dev->geometry.size) &&
           (len <= (dev->geometry.size - addr));
}

bootimg_entry_status_t bootimg_entry_check_slot(const flash_dev_t *dev, uint32_t slot_addr,
                                                uint32_t payload_size,
                                                const bootimg_entry_map_t *map,
                                                bootimg_entry_t *out)
{
    bootimg_entry_status_t status = BOOTIMG_ENTRY_E_ARG;

    if ((dev != NULL) && (map != NULL) && (slot_addr <= (UINT32_MAX - IMAGE_PAYLOAD_OFFSET)) &&
        inside_device(dev, slot_addr + IMAGE_PAYLOAD_OFFSET, BOOTIMG_ENTRY_TABLE_SIZE) &&
        (map->cpu_base <= (UINT32_MAX - (slot_addr + IMAGE_PAYLOAD_OFFSET)))) {
        uint8_t bytes[BOOTIMG_ENTRY_TABLE_SIZE];
        const uint32_t table = map->cpu_base + slot_addr + IMAGE_PAYLOAD_OFFSET;

        if (dev->read(dev->ctx, slot_addr + IMAGE_PAYLOAD_OFFSET, bytes, sizeof(bytes)) !=
            FLASH_OK) {
            status = BOOTIMG_ENTRY_E_FLASH;
        } else {
            uint32_t words[BOOTIMG_ENTRY_TABLE_WORDS];

            for (uint32_t i = 0U; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
                words[i] = le32(bytes, i * 4U);
            }

            status = bootimg_entry_check_table(words, table, payload_size, map, out);
        }
    }

    return status;
}

/* Checks a to c: the header read again, its fields and its id. Fills `header`. */
static bootimg_entry_status_t check_header(const bootimg_entry_jump_t *in, image_header_t *header)
{
    bootimg_entry_status_t status = BOOTIMG_ENTRY_OK;
    uint8_t bytes[IMAGE_HEADER_SIZE];
    uint8_t id[BOOT_IMAGE_ID_SIZE];

    if (in->dev->read(in->dev->ctx, in->slot_addr, bytes, sizeof(bytes)) != FLASH_OK) {
        status = BOOTIMG_ENTRY_E_FLASH;
    } else if (image_header_decode(bytes, header) != IMAGE_OK) {
        status = BOOTIMG_ENTRY_E_HEADER;
    } else if (header->target != in->target) {
        status = BOOTIMG_ENTRY_E_TARGET;
    } else if ((header->payload_size == 0U) ||
               (header->payload_size > (in->slot_size - IMAGE_HEADER_SIZE))) {
        status = BOOTIMG_ENTRY_E_SIZE;
    } else if (header->image_version != in->version) {
        status = BOOTIMG_ENTRY_E_VERSION;
    } else if (!bootimg_image_id(header, id) || (memcmp(id, in->validated_id, sizeof(id)) != 0)) {
        status = BOOTIMG_ENTRY_E_ID;
    } else {
        /* the header is the one that was validated */
    }

    return status;
}

bootimg_entry_status_t bootimg_entry_check_jump(const bootimg_entry_jump_t *in,
                                                const bootimg_entry_map_t *map,
                                                bootimg_entry_t *out)
{
    bootimg_entry_status_t status = BOOTIMG_ENTRY_E_ARG;

    if ((in != NULL) && (map != NULL) && (in->dev != NULL) && (in->validated_id != NULL) &&
        (in->slot_size > (IMAGE_HEADER_SIZE + BOOTIMG_ENTRY_TABLE_SIZE)) &&
        inside_device(in->dev, in->slot_addr, in->slot_size)) {
        image_header_t header;

        status = check_header(in, &header);

        if (status == BOOTIMG_ENTRY_OK) {
            status =
                bootimg_entry_check_slot(in->dev, in->slot_addr, header.payload_size, map, out);
        }

        if ((status == BOOTIMG_ENTRY_OK) && in->written_outside_meta) {
            status = BOOTIMG_ENTRY_E_WRITTEN;
        }
    }

    return status;
}

const char *bootimg_entry_status_name(bootimg_entry_status_t status)
{
    static const char *const names[] = {
        "ok",     "bad_argument", "flash_error", "table_align", "payload_size",
        "stack",  "reset",        "handler",     "vector",      "header",
        "target", "size",         "version",     "id",          "written"};
    const char *name = "unknown";

    if ((uint32_t)status < (uint32_t)(sizeof(names) / sizeof(names[0]))) {
        name = names[status];
    }

    return name;
}
