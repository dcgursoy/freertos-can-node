/* SPDX-License-Identifier: MIT */
/*
 * The hold point of the flash's status read (posix_flash.h). Empty: only a test program gives it
 * a body, by -Wl,--wrap=posix_flash_test_hold_in_get_info. It lives apart from posix_flash.c
 * because the linker can redirect a call from posix_flash.c only to a function that another
 * object file defines.
 */
#include "posix_flash.h"

void posix_flash_test_hold_in_get_info(void)
{
}
