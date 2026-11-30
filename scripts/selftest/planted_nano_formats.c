/* SPDX-License-Identifier: MIT */
/*
 * Deliberately wrong code. It is never compiled into anything.
 *
 * scripts/static-analysis.sh --target cm3 runs scripts/format_check_nano.py on this file and
 * requires it to report exactly the lines marked "reported" below, and to fail. All but the
 * PRIuMAX line compile without a warning with gcc's -Wformat=2, which checks against the full
 * C library: newlib-nano prints the conversion as text, or nothing, for each and goes on.
 * (This newlib makes PRIuMAX a plain "u", which -Wformat rejects for a uintmax_t; a C library
 * that makes it "llu" would not be caught by the compiler. It makes PRIu8 and PRIxLEAST8
 * "hh" conversions, and PRIuFAST8 a plain "u" that another newlib may make "hhu".) The lines
 * marked "not reported" are conversions nano has, and text that only looks like one.
 *
 * The self-test gives the script this file both ways: as written, and through the compile
 * command of a module of lib/ in the cm3 build with -E. The two lines that build a conversion
 * from a macro of this file are only seen in the preprocessed text.
 */
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

/* A project's own format fragments, which the source text does not show to be conversions. */
#define PLANTED_PRIuSIZE "zu"
#define PLANTED_PERCENT "%"

_Static_assert(sizeof(int) == 4U, "a message is not formatted: 100 % fits"); /* not reported */

void planted_nano_formats(char *buffer, size_t size, uint64_t wide, uint32_t word, double real);
void planted_nano_formats(char *buffer, size_t size, uint64_t wide, uint32_t word, double real)
{
    /* The one the gate is about: a 64-bit counter printed with %llu. */
    (void)snprintf(buffer, size, "%llu", (unsigned long long)wide); /* reported */
    (void)snprintf(buffer, size, "%zu bytes", size);                /* reported */
    (void)snprintf(buffer, size, "%jd", (intmax_t)word);            /* reported */
    (void)snprintf(buffer, size, "%td", (ptrdiff_t)word);           /* reported */
    (void)snprintf(buffer, size, "%.3f", real);                     /* reported */
    (void)snprintf(buffer, size, "%" PRIuMAX, (uintmax_t)wide);     /* reported */
    (void)snprintf(buffer, size, "%hhu", (unsigned char)word);      /* reported */
    /* The same "hh", from <inttypes.h>, outside the literal. */
    (void)snprintf(buffer, size, "%" PRIu8, (uint8_t)word);              /* reported */
    (void)snprintf(buffer, size, "%" PRIxLEAST8, (uint_least8_t)word);   /* reported */
    (void)snprintf(buffer, size, "%" PRIuFAST8, (uint_fast8_t)word);     /* reported */
    /* Split across literals, as the compiler joins them: reported where the conversion starts. */
    (void)snprintf(buffer, size, "%" /* reported */
                                 "ll"
                                 "x",
                   (unsigned long long)wide);
    /* Completed by a macro of the project, outside the literal; reported where it is used. */
    (void)snprintf(buffer, size, "%" PLANTED_PRIuSIZE " bytes", size);       /* reported */
    (void)snprintf(buffer, size, PLANTED_PERCENT "lld", (long long)wide);    /* reported */

    (void)snprintf(buffer, size, "%" PRIu32 " %lu %u%% %-8lx %hu %5.3s %c %p", word,
                   (unsigned long)word, (unsigned)word, (unsigned long)word,
                   (unsigned short)word, "text", 'c', (void *)buffer); /* not reported */
}
