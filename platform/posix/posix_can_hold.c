/* SPDX-License-Identifier: MIT */
/*
 * The hold point of the CAN controller's hardware thread (posix_platform.h). Empty: only a test
 * program gives it a body, by -Wl,--wrap=posix_can_test_hold_before_take. It lives apart from
 * posix_can.c because the linker can redirect a call from posix_can.c only to a function that
 * another object file defines.
 */
#include "posix_platform.h"

void posix_can_test_hold_before_take(void)
{
}
