/* SPDX-License-Identifier: MIT */
#include "cm3_wdg.h"

#include <stdbool.h>

#include "cm3_cpu.h"
#include "cm3_regs.h"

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

        cm3_wdg_arm(timeout_ms * CM3_WDG_COUNTS_PER_MS);
        s_started = true;
        cm3_irq_restore(primask);
        ok = true;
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
