/* SPDX-License-Identifier: MIT */
#include "cm3_retained.h"

#include <stddef.h>

/* Placed at 0x2001FF00 by ld/memory.ld, which asserts the address. */
__attribute__((section(".retained"))) plat_retained_cell_t cm3_retained_cell;

static retained_info_t s_info;
static bool s_opened;

void cm3_retained_open(bool keep_reason)
{
    retained_cell_open(&cm3_retained_cell, NULL, keep_reason, &s_info);
    s_opened = true;
}

const retained_info_t *cm3_retained_info(void)
{
    if (!s_opened) {
        retained_info_no_cell(&s_info);
    }

    return &s_info;
}

bool cm3_retained_set_handoff(const plat_boot_handoff_t *handoff)
{
    return retained_cell_set_handoff(&cm3_retained_cell, handoff);
}

void cm3_retained_note_reset(plat_reset_reason_t reason)
{
    retained_cell_note_reset(&cm3_retained_cell, reason);
}

plat_reset_reason_t plat_reset_cause(void)
{
    return cm3_retained_info()->cause;
}

bool plat_boot_handoff(plat_boot_handoff_t *out)
{
    const retained_info_t *const info = cm3_retained_info();
    bool have = false;

    if ((out != NULL) && info->have_handoff) {
        *out = info->handoff;
        have = true;
    }

    return have;
}
