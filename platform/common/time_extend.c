/* SPDX-License-Identifier: MIT */
#include "time_extend.h"

uint64_t time_extend(uint32_t wraps, uint32_t elapsed, bool wrap_pending)
{
    uint64_t high = (uint64_t)wraps;

    /* A pending wrap with a small count since it: the counter was read after the wrap. */
    if (wrap_pending && (elapsed < TIME_EXTEND_HALF)) {
        high++;
    }

    return (high << 32U) | (uint64_t)elapsed;
}
