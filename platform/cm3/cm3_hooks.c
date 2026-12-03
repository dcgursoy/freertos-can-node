/* SPDX-License-Identifier: MIT */
/*
 * The kernel's hooks on the Cortex-M3, the handler behind configASSERT(), and the life-cycle
 * functions of platform.h that a target has in their simplest form.
 *
 * The three fatal handlers mask every interrupt (PRIMASK) before anything else: after a detected
 * failure nothing else may run, not even an interrupt that a critical section would let through.
 * Then the log ring is flushed, polled (cm3_log_panic()), so that the lines logged before the
 * failure come before its report, and the report is a line in the host's format,
 * "FATAL <what>: <detail> <number>", put together without the C library (cm3_text.h). plat_reset()
 * adds the stack report and the line "reset: <REASON>" and resets; the next start reads the
 * reason from the retained cell.
 */
#include <stdbool.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "task.h"

#include "cm3_cpu.h"
#include "cm3_log.h"
#include "cm3_text.h"
#include "platform.h"

static void fatal_message(const char *what, const char *detail, int32_t number)
{
    cm3_text_t line;

    cm3_log_panic();
    cm3_text_init(&line);
    cm3_text_put(&line, "FATAL ");
    cm3_text_put(&line, what);
    cm3_text_put(&line, ": ");
    cm3_text_put(&line, detail);
    cm3_text_put(&line, " ");
    cm3_text_put_i32(&line, number);
    cm3_text_write(&line);
}

void vApplicationIdleHook(void)
{
    static bool registered = false;

    if (!registered) {
        /* The kernel creates the idle task, so this is the first chance to register it. */
        registered = true;
        plat_task_enter("IDLE");
    }

    /* Sleep until the next interrupt: the tick at the latest. */
    cm3_wfi();
}

void plat_assert_failed(const char *file, int line)
{
    (void)cm3_irq_save();
    fatal_message("assertion failed", file, (int32_t)line);
    plat_reset(PLAT_RESET_ASSERT);
}

void vApplicationMallocFailedHook(void)
{
    (void)cm3_irq_save();
    fatal_message("pvPortMalloc failed", "free heap bytes", (int32_t)xPortGetFreeHeapSize());
    plat_reset(PLAT_RESET_MALLOC_FAILED);
}

/* The signature is the kernel's; `name` cannot be made const here. */
/* cppcheck-suppress constParameterPointer */
void vApplicationStackOverflowHook(TaskHandle_t task, char *name)
{
    (void)task;
    (void)cm3_irq_save();
    fatal_message("stack overflow in task", name, 0);
    plat_reset(PLAT_RESET_STACK_OVERFLOW);
}

/* A target has no orderly stop: nothing outside asks for one. */
bool plat_shutdown_requested(void)
{
    return false;
}

/* The node never stops on the target (app_start() with run_seconds 0), so nothing calls this; a
 * call is a fault of the program. vPortEndScheduler() would only assert as well. */
void plat_end_scheduler(void)
{
    plat_assert_failed(__FILE__, __LINE__);
}
