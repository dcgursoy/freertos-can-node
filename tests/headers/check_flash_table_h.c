/* SPDX-License-Identifier: MIT */
/* Header check (see CMakeLists.txt in this directory): the header below compiles on its own,
 * with every check of the table in it. */
#include "flash_table.h"

/* A translation unit has to declare something, and this also uses the header. */
_Static_assert(FLASH_TABLE_SECTOR_COUNT == 514U, "two metadata sectors and two slots of 256");
