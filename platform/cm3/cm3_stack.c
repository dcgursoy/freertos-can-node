/* SPDX-License-Identifier: MIT */
/*
 * plat_task_enter() and plat_stack_report() on the Cortex-M3, and the main stack's figures
 * (cm3_stack.h). The kernel's own high-water mark is right here, unlike on the host: the task's
 * code runs on the stack the kernel created and painted.
 */
#include "cm3_stack.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "task.h"

#include "cm3_cpu.h"
#include "cm3_startup.h"
#include "cm3_text.h"
#include "platform.h"

/* The configured size is read from the TCB, which keeps the top of the stack only with this
 * option; it changes the TCB for every file, so it is set in FreeRTOSConfig.h. */
#if (configRECORD_STACK_HIGH_ADDRESS != 1)
#error "cm3_stack.c needs configRECORD_STACK_HIGH_ADDRESS 1 in FreeRTOSConfig.h"
#endif

/* The node's 7 tasks and IDLE, with room to spare. */
#define REGISTRY_MAX 16U

typedef struct {
    char name[16];
    TaskHandle_t task;
    uint32_t configured; /* bytes from the stack's lowest word to the top the kernel recorded */
} entry_t;

/* An entry is complete before s_count counts it: both are written in one critical section, and
 * a reader takes s_count first. Tasks are never deleted, so an entry never goes stale. */
static entry_t s_entries[REGISTRY_MAX];
static volatile uint32_t s_count;
static cm3_msp_info_t s_msp;
static volatile bool s_msp_repainted; /* the handlers' measurement has begun (cm3_stack.h) */

/* CONTROL.SPSEL: Thread mode runs on the process stack. */
#define CONTROL_SPSEL 0x2U

/* The first call from a task: paint the whole main stack for the handlers (cm3_stack.h, THE MAIN
 * STACK). PRIMASK, not a critical section: the handlers above configMAX_SYSCALL_INTERRUPT_PRIORITY
 * (timer 0's wrap) use the main stack as well. */
static void repaint_msp_once(void)
{
    const uint32_t primask = cm3_irq_save();

    if (!s_msp_repainted) {
        configASSERT((cm3_ipsr() == 0U) && ((cm3_control() & CONTROL_SPSEL) != 0U));
        cm3_msp_repaint_all();
        s_msp_repainted = true;
    }
    cm3_irq_restore(primask);
}

static uint32_t configured_bytes(TaskHandle_t task)
{
    TaskStatus_t status;

    vTaskGetInfo(task, &status, pdFALSE, eRunning);

    /* From the lowest word to the highest, as addresses (rule 11.4, deviated for this file):
     * MISRA's rule 18.4 counts the difference of two pointers into the same buffer as pointer
     * arithmetic as well. */
    const uint32_t low = (uint32_t)(uintptr_t)status.pxStackBase;
    const uint32_t high = (uint32_t)(uintptr_t)status.pxEndOfStack;

    return (high - low) + (uint32_t)sizeof(StackType_t);
}

void plat_task_enter(const char *name)
{
    TaskHandle_t self = xTaskGetCurrentTaskHandle();
    const uint32_t configured = configured_bytes(self);

    repaint_msp_once();

    taskENTER_CRITICAL();
    {
        const uint32_t index = s_count;

        if (index < REGISTRY_MAX) {
            entry_t *const entry = &s_entries[index];
            uint32_t i = 0U;

            while ((i < (sizeof(entry->name) - 1U)) && (name[i] != '\0')) {
                entry->name[i] = name[i];
                i++;
            }
            entry->name[i] = '\0';
            entry->task = self;
            entry->configured = configured;
            s_count = index + 1U;
        }
    }
    taskEXIT_CRITICAL();
}

static uint32_t peak_of(const entry_t *entry)
{
    TaskHandle_t task = entry->task;
    const uint32_t free_words = (uint32_t)uxTaskGetStackHighWaterMark(task);
    const uint32_t free_bytes = free_words * (uint32_t)sizeof(StackType_t);

    return (free_bytes < entry->configured) ? (entry->configured - free_bytes) : 0U;
}

size_t plat_stack_report(plat_stack_info_t *out, size_t max_entries)
{
    const uint32_t count = s_count;
    size_t written = 0U;

    for (uint32_t i = 0U; (i < count) && (written < max_entries); i++) {
        const entry_t *const entry = &s_entries[i];

        for (uint32_t c = 0U; c < (uint32_t)sizeof(out[written].name); c++) {
            out[written].name[c] = entry->name[c];
        }
        out[written].peak_bytes = peak_of(entry);
        out[written].start_bytes = 0U;
        out[written].size_bytes = entry->configured;
        out[written].configured_bytes = entry->configured;
        written++;
    }

    return written;
}

void cm3_stack_scheduler_starts(void)
{
    s_msp.size_bytes = cm3_msp_size_bytes();
    s_msp.main_peak = cm3_msp_peak_bytes();
}

void cm3_stack_msp(cm3_msp_info_t *out)
{
    *out = s_msp;
    out->size_bytes = cm3_msp_size_bytes();
    out->handler_peak = s_msp_repainted ? cm3_msp_peak_bytes() : 0U;
}

void cm3_stack_print_report(void)
{
    const uint32_t count = s_count;
    cm3_msp_info_t msp;
    cm3_text_t line;

    for (uint32_t i = 0U; i < count; i++) {
        cm3_text_init(&line);
        cm3_text_put(&line, "stack ");
        cm3_text_put(&line, s_entries[i].name);
        cm3_text_put(&line, " peak ");
        cm3_text_put_u32(&line, peak_of(&s_entries[i]));
        cm3_text_put(&line, " of ");
        cm3_text_put_u32(&line, s_entries[i].configured);
        cm3_text_put(&line, " bytes");
        cm3_text_write(&line);
    }

    cm3_stack_msp(&msp);
    cm3_text_init(&line);
    cm3_text_put(&line, "stack MSP peak ");
    cm3_text_put_u32(&line, msp.handler_peak);
    cm3_text_put(&line, " of ");
    cm3_text_put_u32(&line, msp.size_bytes);
    cm3_text_put(&line, " bytes (main before the scheduler ");
    cm3_text_put_u32(&line, msp.main_peak);
    cm3_text_put(&line, ")");
    cm3_text_write(&line);
}
