/* SPDX-License-Identifier: MIT */
/* Header check (see CMakeLists.txt in this directory): the header below compiles on its own. */
#include "time_extend.h"

/* A translation unit has to declare something, and this also uses the header: a pending wrap is
 * decided by half the 32-bit period. */
_Static_assert(TIME_EXTEND_HALF == 0x80000000U, "half of 2^32");
