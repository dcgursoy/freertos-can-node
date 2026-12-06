/* SPDX-License-Identifier: MIT */
#include "node_stats.h"

#include <string.h>

#include "FreeRTOS.h"
#include "task.h"

/* Static: TaskStatus_t is large and this runs on a task stack. Only the health task calls the
 * functions of this file. */
static TaskStatus_t s_status[NODE_STATS_MAX_TASKS];

static void copy_task(node_task_stats_t *task, const TaskStatus_t *status)
{
    (void)memset(task, 0, sizeof(*task));
    (void)strncpy(task->name, status->pcTaskName, NODE_STATS_NAME_LEN - 1U);
    task->priority = (uint32_t)status->uxCurrentPriority;
    task->run_time_us = (uint64_t)status->ulRunTimeCounter;
}

void node_stats_capture_tasks(node_stats_t *out)
{
    configRUN_TIME_COUNTER_TYPE total = 0U;
    const UBaseType_t count = uxTaskGetSystemState(s_status, NODE_STATS_MAX_TASKS, &total);

    out->total_run_time_us = (uint64_t)total;
    out->tick_count = (uint64_t)xTaskGetTickCount();
    out->task_count = (uint32_t)count;

    for (UBaseType_t i = 0U; i < count; i++) {
        copy_task(&out->tasks[i], &s_status[i]);
    }

    /* uxTaskGetSystemState() returns 0 when the array is too small for all tasks. */
    out->valid = (count > 0U);
}

void node_stats_capture_can(node_stats_t *out)
{
    can_io_get_stats(&out->can_io, &out->can_queue);
    can_io_get_slot_stats(out->can_slots);
}

/* What node_stats_task() looks for, and whether it found it; its entry goes to s_status[0].
 * In the file and not in the callback's context, which would be a pointer to void converted
 * back (MISRA rule 11.5); one task calls this file's functions. */
static const char *s_search_name;
static bool s_search_found;

/* Called for every task with the scheduler suspended. Only the named task's figures are read,
 * and without its free stack space, which vTaskGetInfo() finds by scanning the stack:
 * uxTaskGetSystemState() asks for it for every task, and no frame uses it. */
static void match_task(TaskHandle_t task, eTaskState state, void *context)
{
    (void)context;

    if (!s_search_found &&
        (strncmp(pcTaskGetName(task), s_search_name, NODE_STATS_NAME_LEN) == 0)) {
        vTaskGetInfo(task, &s_status[0], pdFALSE, state);
        s_search_found = true;
    }
}

bool node_stats_task(const char *name, node_task_stats_t *out, uint64_t *total_us)
{
    configRUN_TIME_COUNTER_TYPE total = 0U;

    s_search_name = name;
    s_search_found = false;
    (void)uxTaskCallForEachTask(match_task, NULL, &total);

    if (s_search_found) {
        copy_task(out, &s_status[0]);
        /* The priority the task was created with, not one it inherits for a moment. */
        out->priority = (uint32_t)s_status[0].uxBasePriority;
        *total_us = (uint64_t)total;
    }

    return s_search_found;
}
