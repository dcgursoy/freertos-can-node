/* SPDX-License-Identifier: MIT */
/* Header check (see tests/headers/CMakeLists.txt): the header below compiles on its own. Every
 * other header of platform/cm3 is the first include of its own .c file, which checks it; this one
 * and cm3_cpu.h have no .c file of their own. */
#include "cm3_regs.h"

/* A translation unit has to declare something, and this also uses the header. */
_Static_assert(CM3_CLOCK_HZ == 25000000U, "the AN385's 25 MHz");
