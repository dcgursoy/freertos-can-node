/* SPDX-License-Identifier: MIT */
/* Header check (see CMakeLists.txt in this directory): the header below compiles on its own. */
#include "boot_common.h"

/* A translation unit has to declare something, and this also uses the header: the longest
 * version text, "255.255.65535", fits with its terminating zero. */
_Static_assert(BOOT_COMMON_VERSION_TEXT >= sizeof("255.255.65535"), "a version text fits");
