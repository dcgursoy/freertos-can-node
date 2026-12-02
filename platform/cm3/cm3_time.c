/* SPDX-License-Identifier: MIT */
#include "cm3_time.h"

#include "cm3_regs.h"
#include "platform.h"
#include "time_extend.h"

/* Wraps counted since the start; the interrupt handler writes it, readers read it twice. */
static volatile uint32_t s_wraps;
static bool s_polled;

void cm3_time_start(bool polled)
{
    TIMER0_CTRL = 0U;
    TIMER0_INTSTATUS = 1U;
    s_wraps = 0U;
    s_polled = polled;
    TIMER0_RELOAD = 0xFFFFFFFFU;
    TIMER0_VALUE = 0xFFFFFFFFU;
    /* IRQEN also when polled: it is what sets INTSTATUS at a wrap. The NVIC line stays off. */
    TIMER0_CTRL = TIMER_CTRL_ENABLE | TIMER_CTRL_IRQEN;
}

void cm3_time_wrap_handler(void)
{
    TIMER0_INTSTATUS = 1U;
    s_wraps = s_wraps + 1U;
}

uint64_t cm3_time_counts(void)
{
    uint32_t before;
    uint32_t after;
    uint32_t elapsed;
    bool pending;

    if (s_polled && ((TIMER0_INTSTATUS & 1U) != 0U)) {
        cm3_time_wrap_handler();
    }

    /* The wrap count around the counter and its flag: equal counts mean no wrap was counted in
     * between (time_extend.h, THE READ). */
    do {
        before = s_wraps;
        elapsed = 0xFFFFFFFFU - TIMER0_VALUE;
        pending = (TIMER0_INTSTATUS & 1U) != 0U;
        after = s_wraps;
    } while (before != after);

    return time_extend(before, elapsed, pending);
}

void cm3_time_wait_ns(uint32_t ns)
{
    const uint64_t deadline =
        cm3_time_counts() + (((uint64_t)ns + (CM3_TIME_NS_PER_COUNT - 1U)) / CM3_TIME_NS_PER_COUNT);

    while (cm3_time_counts() < deadline) {
        /* busy: the bootloader has nothing else to do */
    }
}

uint64_t plat_time_ns(void)
{
    return cm3_time_counts() * CM3_TIME_NS_PER_COUNT;
}

uint64_t plat_run_time_counter_us(void)
{
    return cm3_time_counts() / (1000U / CM3_TIME_NS_PER_COUNT);
}
