/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The few Cortex-M3 instructions C cannot express, each in a function of its own, so that the
 * assembly of platform/cm3 is in three places only: here, the vector table and reset handler
 * (cm3_startup.c) and the switch to an image (cm3_jump.c). MISRA directive 4.3 is deviated for
 * those three files (docs/misra-deviations.md).
 */
#ifndef FCN_CM3_CPU_H
#define FCN_CM3_CPU_H

#include <stdint.h>

/** Mask every interrupt but NMI and HardFault (PRIMASK = 1); returns PRIMASK as it was. */
static inline uint32_t cm3_irq_save(void)
{
    uint32_t primask;

    __asm__ volatile("mrs %0, primask\n"
                     "cpsid i"
                     : "=r"(primask)
                     :
                     : "memory");
    return primask;
}

/** PRIMASK as cm3_irq_save() found it. */
static inline void cm3_irq_restore(uint32_t primask)
{
    __asm__ volatile("msr primask, %0" : : "r"(primask) : "memory");
}

/** PRIMASK, CONTROL and the main stack pointer as they are. */
static inline uint32_t cm3_primask(void)
{
    uint32_t value;

    __asm__ volatile("mrs %0, primask" : "=r"(value));
    return value;
}

static inline uint32_t cm3_control(void)
{
    uint32_t value;

    __asm__ volatile("mrs %0, control" : "=r"(value));
    return value;
}

static inline uint32_t cm3_msp(void)
{
    uint32_t value;

    __asm__ volatile("mrs %0, msp" : "=r"(value));
    return value;
}

/** BASEPRI as it is: the priority value at and below which a critical section of the FreeRTOS
 *  port holds interrupts off (configMAX_SYSCALL_INTERRUPT_PRIORITY), 0 outside one. */
static inline uint32_t cm3_basepri(void)
{
    uint32_t value;

    __asm__ volatile("mrs %0, basepri" : "=r"(value));
    return value;
}

/** The number of the exception being handled (IPSR), 0 in Thread mode. */
static inline uint32_t cm3_ipsr(void)
{
    uint32_t value;

    __asm__ volatile("mrs %0, ipsr" : "=r"(value));
    return value & 0x1FFU;
}

/** Wait for every memory access to complete, then refetch: after a write to the system control
 *  block that must take effect before the next instruction (VTOR, AIRCR). */
static inline void cm3_barrier(void)
{
    __asm__ volatile("dsb\n"
                     "isb"
                     :
                     :
                     : "memory");
}

/** Sleep until an interrupt (or forever, with every interrupt disabled). */
static inline void cm3_wfi(void)
{
    __asm__ volatile("wfi" : : : "memory");
}

#endif /* FCN_CM3_CPU_H */
