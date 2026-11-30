/* SPDX-License-Identifier: MIT */
/* Header check (see CMakeLists.txt in this directory): the header below compiles on its own. */
#include "retained_cell.h"

/* A translation unit has to declare something, and this also uses the header: the cell it works
 * on is the one of layout version 1. */
_Static_assert(sizeof(plat_retained_cell_t) == 36U, "the cell of layout version 1");
