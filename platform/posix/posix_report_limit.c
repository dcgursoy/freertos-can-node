/* SPDX-License-Identifier: MIT */
/* The rate limit of a repeated log line (posix_report_limit.h). */
#include "posix_report_limit.h"

void posix_report_limit_init(posix_report_limit_t *limit, uint64_t interval_ns)
{
    limit->interval_ns = interval_ns;
    limit->next_ns = 0U;
    limit->unreported = 0U;
}

uint64_t posix_report_limit_count(posix_report_limit_t *limit, uint64_t now_ns)
{
    uint64_t reported = 0U;

    limit->unreported++;

    if (now_ns >= limit->next_ns) {
        reported = limit->unreported;
        limit->unreported = 0U;
        limit->next_ns = now_ns + limit->interval_ns;
    }

    return reported;
}
