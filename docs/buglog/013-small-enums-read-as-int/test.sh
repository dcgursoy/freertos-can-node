#!/usr/bin/env bash
# The test that caught the bug: the E2E state machine's unit test, run on the Cortex-M3 in QEMU
# by the target's runner. Its window checks read an array of e2e_p_check_status_t; under the
# small enums of arm-none-eabi each entry is one byte, so a check that reads the array as int
# sees four entries in one and fails. On the host, where the enum is an int, it passes with the
# bug as well, which is why this entry is verified with --target only.
"$FCN_PYTHON" tools/cm3_run.py "$BUILD/tests/unit/test_e2e_sm"
