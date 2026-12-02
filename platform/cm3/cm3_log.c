/* SPDX-License-Identifier: MIT */
#include "cm3_log.h"

#include "cm3_uart.h"
#include "platform.h"

void cm3_log_polled_sink(const char *line, size_t len)
{
    cm3_uart_write(UART0_BASE, line, len);
}

void cm3_log_start_polled(log_level_t level)
{
    cm3_uart_start(UART0_BASE);
    log_init(cm3_log_polled_sink, plat_time_ns, level);
}
