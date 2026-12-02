/* SPDX-License-Identifier: MIT */
/* Header check (see tests/headers/CMakeLists.txt): the header below compiles on its own. Every
 * other header of platform/cm3 is the first include of its own .c file, which checks it; this one
 * and cm3_regs.h have no .c file of their own. */
#include "cm3_cpu.h"

/* A translation unit has to declare something, and this also uses the header. */
uint32_t check_cm3_cpu_h(void);

uint32_t check_cm3_cpu_h(void)
{
    return cm3_primask();
}
