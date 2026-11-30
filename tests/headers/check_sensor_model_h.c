/* SPDX-License-Identifier: MIT */
/* Header check (see CMakeLists.txt in this directory): the header below compiles on its own. */
#include "sensor_model.h"

/* A translation unit has to declare something, and this also uses the header: the load profile
 * lasts 20 s at the sensor task's 10 ms. */
_Static_assert(SENSOR_MODEL_PROFILE_STEPS == 2000U, "20 s of readings");
