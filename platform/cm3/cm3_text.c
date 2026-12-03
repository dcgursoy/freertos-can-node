/* SPDX-License-Identifier: MIT */
#include "cm3_text.h"

#include <stddef.h>

#include "cm3_regs.h"
#include "cm3_uart.h"

void cm3_text_init(cm3_text_t *line)
{
    line->length = 0U;
}

/* Room is kept for the newline. */
static void put_char(cm3_text_t *line, char c)
{
    if (line->length < (CM3_TEXT_MAX - 1U)) {
        line->text[line->length] = c;
        line->length++;
    }
}

void cm3_text_put(cm3_text_t *line, const char *text)
{
    const char *const shown = (text != NULL) ? text : "?";

    for (uint32_t i = 0U; shown[i] != '\0'; i++) {
        put_char(line, shown[i]);
    }
}

void cm3_text_put_u32(cm3_text_t *line, uint32_t value)
{
    static const char DIGITS[] = "0123456789";
    char digits[10];
    uint32_t count = 0U;
    uint32_t rest = value;

    do {
        digits[count] = DIGITS[rest % 10U];
        count++;
        rest /= 10U;
    } while (rest != 0U);

    while (count > 0U) {
        count--;
        put_char(line, digits[count]);
    }
}

void cm3_text_put_i32(cm3_text_t *line, int32_t value)
{
    if (value < 0) {
        put_char(line, '-');
        /* The magnitude, modulo 2^32: right for INT32_MIN too. */
        cm3_text_put_u32(line, 0U - (uint32_t)value);
    } else {
        cm3_text_put_u32(line, (uint32_t)value);
    }
}

void cm3_text_write(cm3_text_t *line)
{
    line->text[line->length] = '\n';
    cm3_uart_write(UART0_BASE, line->text, (size_t)line->length + 1U);
}
