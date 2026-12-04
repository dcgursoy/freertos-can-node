/* SPDX-License-Identifier: MIT */
#include "cm3_wdg.h"

#include <stdbool.h>

#include "cm3_cpu.h"
#include "cm3_regs.h"

/* Set by this program's first plat_wdg_start(). The bootloader and the image are two programs,
 * each with its own s_started, and they use the RAM in turn (ld/memory.ld): the image's startup
 * clears its .bss, so the image's first start finds this false and takes the bootloader's arming
 * (cm3_wdg_arm() at the jump) over, and every later start in the same run is refused. */
static bool s_started;

void cm3_wdg_arm(uint32_t load)
{
    WDOG_LOCK = CM3_WDG_UNLOCK;
    WDOG_LOAD = load;
    WDOG_INTCLR = 1U; /* clears a pending interrupt and starts the count from LOAD */
    WDOG_CONTROL = WDOG_CONTROL_INTEN | WDOG_CONTROL_RESEN;
    WDOG_LOCK = CM3_WDG_LOCK;
}

bool plat_wdg_start(uint32_t timeout_ms)
{
    bool ok = false;

    if ((timeout_ms >= PLAT_WDG_TIMEOUT_MIN_MS) && (timeout_ms <= PLAT_WDG_TIMEOUT_MAX_MS)) {
        const uint32_t primask = cm3_irq_save();

        /* The test and the set under one mask, so that of two starts exactly one arms. */
        if (!s_started) {
            cm3_wdg_arm(timeout_ms * CM3_WDG_COUNTS_PER_MS);
            s_started = true;
            ok = true;
        }
        cm3_irq_restore(primask);
    }

    return ok;
}

void plat_wdg_kick(void)
{
    if (s_started) {
        const uint32_t primask = cm3_irq_save();

        WDOG_LOCK = CM3_WDG_UNLOCK;
        WDOG_INTCLR = 1U;
        WDOG_LOCK = CM3_WDG_LOCK;
        cm3_irq_restore(primask);
    }
}
