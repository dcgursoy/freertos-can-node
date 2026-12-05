/* SPDX-License-Identifier: MIT */
#include "cm3_uart.h"

void cm3_uart_start(uint32_t base)
{
    if ((UART_CTRL(base) & UART_CTRL_TX_EN) == 0U) {
        /* The divisor first: QEMU warns about a transmitter enabled with one below 16. */
        UART_BAUDDIV(base) = UART_BAUDDIV_115200;
        UART_CTRL(base) = UART_CTRL(base) | UART_CTRL_TX_EN;
    }
}

void cm3_uart_enable_rx(uint32_t base)
{
    /* The divisor first, as for the transmitter (QEMU itself warns only when a transmitter is
     * enabled with a divisor below 16). */
    if (UART_BAUDDIV(base) < 16U) {
        UART_BAUDDIV(base) = UART_BAUDDIV_115200;
    }
    UART_CTRL(base) = UART_CTRL(base) | UART_CTRL_RX_EN | UART_CTRL_RX_INTEN;
}

static void put_byte(uint32_t base, char byte)
{
    while ((UART_STATE(base) & UART_STATE_TXFULL) != 0U) {
        /* wait for room */
    }
    UART_DATA(base) = (uint32_t)(uint8_t)byte;
}

void cm3_uart_write(uint32_t base, const char *data, size_t len)
{
    cm3_uart_start(base);

    for (size_t i = 0U; i < len; i++) {
        put_byte(base, data[i]);
    }
}

void cm3_uart_puts(uint32_t base, const char *text)
{
    size_t len = 0U;

    while (text[len] != '\0') {
        len++;
    }
    cm3_uart_write(base, text, len);
}

void cm3_uart_drain(uint32_t base)
{
    while ((UART_STATE(base) & UART_STATE_TXFULL) != 0U) {
        /* the last byte is still in the buffer */
    }
}

void cm3_uart_stop(uint32_t base)
{
    cm3_uart_drain(base);
    UART_CTRL(base) = 0U;
    UART_BAUDDIV(base) = 0U;
}
