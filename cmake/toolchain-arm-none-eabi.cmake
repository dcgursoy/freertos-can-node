# Cross build for the Cortex-M3 of QEMU's Arm MPS2 AN385 board (qemu-system-arm -M mps2-an385),
# with arm-none-eabi-gcc and newlib-nano. Used by the cm3 preset (CMakePresets.json), which
# also sets FCN_PLATFORM=cm3.
#
# Test programs built here cannot run on the host. CTest starts each one through
# tools/cm3_run.py (CMAKE_CROSSCOMPILING_EMULATOR below), which runs it in QEMU and passes its
# exit status through.
set(CMAKE_SYSTEM_NAME Generic)
set(CMAKE_SYSTEM_PROCESSOR arm)

set(CMAKE_C_COMPILER arm-none-eabi-gcc)
set(CMAKE_AR arm-none-eabi-ar)
set(CMAKE_RANLIB arm-none-eabi-ranlib)

# The CPU flags and nano.specs go into the C flags, which CMake's rule for an executable puts on
# the link line as well: newlib-nano's newlib.h differs from full newlib's, so a file compiled
# against one and linked with the other would disagree about the C library's types and macros.
# Each function and object gets a section of its own, so that --gc-sections drops what no
# program uses.
set(CMAKE_C_FLAGS_INIT
    "-mcpu=cortex-m3 -mthumb --specs=nano.specs -ffunction-sections -fdata-sections")
set(CMAKE_EXE_LINKER_FLAGS_INIT "-Wl,--gc-sections")
# The 64-bit divisions of lib/ and app/ (plat_time_ns() / 1000, for example) are calls to
# libgcc's __aeabi_uldivmod and __aeabi_ldivmod. The driver adds libgcc by itself; naming it
# last as well resolves those calls from any archive on the line, whatever its order.
set(CMAKE_C_STANDARD_LIBRARIES_INIT "-lgcc")

# CMake's compiler checks link a test program, which fails here: a program for this board
# needs a startup file and a linker script, which only the project provides. A static library
# needs neither.
set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)

set(CMAKE_CROSSCOMPILING_EMULATOR python3 "${CMAKE_CURRENT_LIST_DIR}/../tools/cm3_run.py")
