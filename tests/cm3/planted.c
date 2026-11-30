/* SPDX-License-Identifier: MIT */
/*
 * Defects planted on purpose, one program each (tests/cm3/CMakeLists.txt builds this file once
 * per PLANT_* macro). The target's unit tests are only as good as their runner's reports, so
 * CTest passes each of these only if tools/cm3_run.py reports the defect, with the function
 * and the file and line it happened at:
 *
 *   PLANT_divide_by_zero  an integer division by zero: UsageFault DIVBYZERO
 *   PLANT_bus_fault       a load from 0x60000000, where the AN385 has nothing: a precise
 *                         BusFault with BFAR 0x60000000
 *   PLANT_stack_overflow  a recursion deeper than the main stack: MemManage in the MPU guard
 *                         below it
 *   PLANT_hang            a loop that never ends: the runner's TIMEOUT, with the function the
 *                         program counter is in
 *   PLANT_lockup          a fault with every exception masked (FAULTMASK): the CPU locks up and
 *                         QEMU aborts, which the runner reports as status 134
 *   PLANT_exit_status_3   no defect: main() returns 3, which the runner must pass through as a
 *                         failure
 */
/*
 * The static analysers read this file too (scripts/static-analysis.sh --target cm3). The
 * defects they report are suppressed where they are planted, each finding by name: here the
 * defect is what the program is for. (The analysers' own planted defects are in
 * scripts/selftest/planted_violations.c, which they must report.)
 */
#include <stdint.h>
#include <stdio.h>

static volatile uint32_t s_sink;

#if defined(PLANT_divide_by_zero)
__attribute__((noinline)) static void plant_divide_by_zero(void)
{
    volatile uint32_t zero = 0U;

    /* cppcheck-suppress zerodiv */
    /* NOLINTNEXTLINE(clang-analyzer-core.DivideZero) */
    s_sink = 100U / zero;
}
#endif

#if defined(PLANT_bus_fault)
__attribute__((noinline)) static void plant_bus_fault(void)
{
    s_sink = *(volatile const uint32_t *)0x60000000U;
}
#endif

#if defined(PLANT_stack_overflow)
/* Each call keeps a 512-byte frame and hands it to the next, so that the compiler can neither
 * shrink the frames nor turn the recursion into a loop. */
/* NOLINTNEXTLINE(misc-no-recursion) */
__attribute__((noinline)) static uint32_t plant_stack_overflow(uint32_t depth,
                                                               const volatile uint8_t *caller)
{
    volatile uint8_t frame[512];

    frame[0] = (uint8_t)depth;
    frame[sizeof(frame) - 1U] = (uint8_t)depth;
    if (depth == 0U) {
        return frame[0];
    }
    return plant_stack_overflow(depth - 1U, frame) + caller[0];
}
#endif

#if defined(PLANT_hang)
__attribute__((noinline)) static void plant_hang(void)
{
    for (;;) {
        s_sink++;
    }
}
#endif

#if defined(PLANT_lockup)
__attribute__((noinline)) static void plant_lockup(void)
{
    __asm__ volatile("cpsid f" ::: "memory"); /* FAULTMASK: no handler can run */
    s_sink = *(volatile const uint32_t *)0x60000000U;
}
#endif

int main(void)
{
    (void)printf("planted defect: start\n");
#if defined(PLANT_divide_by_zero)
    plant_divide_by_zero();
#elif defined(PLANT_bus_fault)
    plant_bus_fault();
#elif defined(PLANT_stack_overflow)
    {
        volatile uint8_t first = 0U;

        s_sink = plant_stack_overflow(1000000U, &first);
    }
#elif defined(PLANT_hang)
    plant_hang();
#elif defined(PLANT_lockup)
    plant_lockup();
#elif defined(PLANT_exit_status_3)
    return 3;
#else
#error "no PLANT_* macro: see tests/cm3/CMakeLists.txt"
#endif
    (void)printf("planted defect: NOT CAUGHT (value %lu)\n", (unsigned long)s_sink);
    return 0;
}
