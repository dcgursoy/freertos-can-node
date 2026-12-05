/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The CMSDK UARTs of the AN385, polled output: UART0 is the console (the log), UART1 the node's
 * CAN mirror (cm3_can.h). QEMU's model sends a byte as soon as DATA is written and has no baud
 * timing; on the harness's side UART0 is a file (-serial file:...), UART1 a file or a TCP
 * connection to a listener on the host (tools/fcn_tools/qemu.py).
 *
 * Polled output works in any context and before .data and .bss are set up: the functions keep no
 * state, so the fault and NMI handlers use them too. One context at a time per UART: two writers
 * interleave their bytes.
 *
 * Input is UART1's only, and interrupt-driven: cm3_uart_enable_rx() turns the receiver and its
 * interrupt on, and cm3_can.c's UART1_RX_Handler reads the bytes (cm3_regs.h, The interrupts).
 */
#ifndef FCN_CM3_UART_H
#define FCN_CM3_UART_H

#include <stddef.h>
#include <stdint.h>

#include "cm3_regs.h"

/** Enable the transmitter of the UART at `base` (UART0_BASE, UART1_BASE), if it is not. */
void cm3_uart_start(uint32_t base);

/** Enable the receiver of the UART at `base` and its receive interrupt in the UART (CTRL.RX_EN,
 *  CTRL.RX_INTEN), setting the divisor if it is not. The NVIC's side is the caller's. */
void cm3_uart_enable_rx(uint32_t base);

/** Send `len` bytes, waiting for room before each. Starts the UART if it is not. */
void cm3_uart_write(uint32_t base, const char *data, size_t len);

/** Send a NUL-terminated string. */
void cm3_uart_puts(uint32_t base, const char *text);

/** Wait until the last byte written has left the transmit buffer. */
void cm3_uart_drain(uint32_t base);

/** The UART at `base` back to its reset state: transmitter off, divisor 0. */
void cm3_uart_stop(uint32_t base);

#endif /* FCN_CM3_UART_H */
