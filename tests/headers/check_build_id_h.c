/* SPDX-License-Identifier: MIT */
/* Header check (see CMakeLists.txt in this directory): the header below compiles on its own. */
#include "build_id.h"

/* A translation unit has to declare something, and this also uses the header. */
_Static_assert(sizeof(fcn_build_id[0]) == 1U, "the build id is a string");
