/* SPDX-License-Identifier: MIT */
/*
 * Tests of the node's statistics writer (platform/posix/node_stats_json.h), the --stats-json
 * output of fcn_node, without a run: the test fills the writer's input itself and compares
 * what it writes, byte for byte, with the expected files in tests/platform/node_stats_json/:
 *
 *   zero.json      every number 0 and every part a run may lack missing: no hand-off, no
 *                  description of the flash, no command acted on, no fault most recent, no
 *                  entity expired, no trace, no transport error, no message protected end to
 *                  end, no name for a message, a task without a stack report;
 *   max.json       every counter at the largest value of its type, every enumeration at its
 *                  last value, every optional part there, every bool true, and the bytes
 *                  whose names have no entry ("unknown", "?", null);
 *   distinct.json  a pseudo-random value from a fixed seed in every member, so that no two
 *                  members of more than one byte hold the same value: a member that prints
 *                  another one's counter shows.
 *
 * A member dropped, renamed, moved or printed with a type too narrow for it changes one of the
 * files. Where the output differs, the test names the first line that does and writes the
 * whole output to <name>.actual.json in its working directory: after checking it, that file
 * is the new expected file. tests/python/test_node_stats_expected.py checks that the expected
 * files are JSON with the same members. A few tests below state the forms of the missing parts
 * on their own, so that they do not depend on the expected files alone.
 */
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "node_stats_json.h"
#include "plat_can.h"
#include "unity.h"

#ifndef NODE_STATS_JSON_EXPECTED_DIR
#error "the build names the directory of the expected files"
#endif

/* The longest task name the kernel keeps (NODE_STATS_NAME_LEN with its terminating zero). */
#define NAME_CHARS (NODE_STATS_NAME_LEN - 1U)

typedef enum { ZERO, MAX, DISTINCT } variant_t;

static node_stats_t s_stats;
static node_stats_json_input_t s_in;
static plat_stack_info_t s_stacks[NODE_STATS_MAX_TASKS];
static app_task_budget_t s_table[2];
static char s_message_names[NODE_STATS_MESSAGES][NODE_STATS_NAME_LEN];
static char s_entity_names[WDGM_MAX_ENTITIES][NODE_STATS_NAME_LEN];
static char s_trace_names[POSIX_TRACE_MAX_TASKS][NODE_STATS_NAME_LEN];
static uint64_t s_random;

void setUp(void)
{
}

void tearDown(void)
{
}

/* xorshift64: fixed seed, so that distinct.json stays what it is. */
static uint64_t next_random(void)
{
    s_random ^= s_random << 13;
    s_random ^= s_random >> 7;
    s_random ^= s_random << 17;
    return s_random;
}

/* The bytes of one part of the input: zeros, ones, or pseudo-random. */
static void fill(variant_t variant, void *part, size_t size)
{
    uint8_t *bytes = part;

    for (size_t i = 0U; i < size; i++) {
        if (variant == DISTINCT) {
            bytes[i] = (uint8_t)next_random();
        } else {
            bytes[i] = (variant == MAX) ? 0xFFU : 0U;
        }
    }
}

/* A bool the writer reads: false, true, or either. Set one by one, so that no bool holds a
 * value other than 0 or 1. */
static bool flag(variant_t variant)
{
    if (variant == DISTINCT) {
        return (next_random() & 1U) != 0U;
    }

    return variant == MAX;
}

/* A bool that says whether an optional part is there: missing in ZERO only, so that the other
 * two give a value to every member of the part. */
static bool present(variant_t variant)
{
    return variant != ZERO;
}

/* One of the values of an enumeration: the first, the last, or one in between. */
static int pick(variant_t variant, int first, int middle, int last)
{
    if (variant == DISTINCT) {
        return middle;
    }

    return (variant == MAX) ? last : first;
}

/* Names of `chars` characters, numbered, in `count` rows of `names`. */
static void make_names(char (*names)[NODE_STATS_NAME_LEN], size_t count, const char *stem,
                       size_t chars)
{
    for (size_t i = 0U; i < count; i++) {
        char name[64];

        (void)snprintf(name, sizeof(name), "%s%02u%s", stem, (unsigned int)i, "_long_enough");
        name[chars] = '\0';
        (void)memcpy(names[i], name, chars + 1U);
    }
}

static void fill_faults(variant_t variant)
{
    fault_monitor_t *faults = &s_stats.faults;
    fault_summary_t *summary = &s_stats.fault_summary;

    if (variant == ZERO) {
        /* All zero, the DTC store without its table: dtc_get() then finds no entry. */
        (void)memset(faults, 0, sizeof(*faults));
        summary->most_recent = (uint8_t)FAULT_NONE;
        return;
    }

    TEST_ASSERT_TRUE(fault_init(
        faults,
        (plat_reset_reason_t)pick(variant, 0, PLAT_RESET_WATCHDOG, PLAT_RESET_MALLOC_FAILED),
        true));
    fill(variant, &faults->verdicts, sizeof(faults->verdicts));
    fill(variant, &faults->health_cycles, sizeof(faults->health_cycles));
    fill(variant, &faults->clears, sizeof(faults->clears));
    fill(variant, &faults->clear_requests, sizeof(faults->clear_requests));
    fill(variant, &faults->dtc.status_changes, sizeof(faults->dtc.status_changes));

    for (uint32_t event = 0U; event < (uint32_t)FAULT_EVENTS; event++) {
        dtc_event_state_t *state = &faults->dtc.event[event];
        const dtc_event_config_t *config = &faults->dtc.events[event];

        fill(variant, &state->status, sizeof(state->status));
        fill(variant, &state->failed_cycles, sizeof(state->failed_cycles));
        /* Within the thresholds, where the fault detection counter is defined: at the top
         * (127), or at either end. */
        if ((variant == MAX) || ((event % 2U) == 0U)) {
            state->counter = config->failed_threshold;
        } else {
            state->counter = config->passed_threshold;
        }
    }

    summary->warning = flag(variant);
    summary->most_recent = (uint8_t)((variant == MAX) ? ((uint32_t)FAULT_EVENTS - 1U) : 1U);
}

static void fill_stats(variant_t variant)
{
    node_stats_t *s = &s_stats;

    fill(variant, s, sizeof(*s));

    s->task_count = (variant == ZERO) ? 1U : NODE_STATS_MAX_TASKS;
    for (uint32_t i = 0U; i < NODE_STATS_MAX_TASKS; i++) {
        (void)snprintf(s->tasks[i].name, NODE_STATS_NAME_LEN, "task%02u_longname", (unsigned int)i);
    }

    s->telemetry_on = flag(variant);
    make_names(s_message_names, NODE_STATS_MESSAGES, "msg", NAME_CHARS);
    for (uint32_t i = 0U; i < NODE_STATS_MESSAGES; i++) {
        node_message_stats_t *message = &s->messages[i];

        /* ZERO: the first without a name, as for a message the application did not describe
         * ("unknown"). One only: the name is the member's key, and two such messages would
         * give "messages" the same key twice. */
        message->name = ((variant == ZERO) && (i == 0U)) ? NULL : s_message_names[i];
        message->protected_e2e = present(variant);
        message->gated = flag(variant);
    }

    s->pack.state =
        (bms_state_t)pick(variant, BMS_STATE_STARTUP, BMS_STATE_NORMAL, BMS_STATE_FAULT);
    if (variant == MAX) {
        /* The signed values at their longest, the most negative (0xFF bytes would be -1). */
        s->pack.current_ma = INT32_MIN;
        for (uint32_t i = 0U; i < BMS_TEMPS; i++) {
            s->pack.temp_dc[i] = INT16_MIN;
        }
    }
    s->pack.current_valid = flag(variant);
    s->pack.pack_valid = flag(variant);

    s->command.have_command = present(variant);
    s->command.telemetry_on = flag(variant);
    s->command.sm.sm_state =
        (e2e_sm_state_t)pick(variant, E2E_SM_DEINIT, E2E_SM_VALID, E2E_SM_INVALID);

    fill_faults(variant);

    node_supervision_stats_t *supervision = &s->supervision;

    supervision->status =
        (wdgm_global_status_t)pick(variant, WDGM_GLOBAL_STATUS_DEACTIVATED,
                                   WDGM_GLOBAL_STATUS_FAILED, WDGM_GLOBAL_STATUS_STOPPED);
    supervision->watchdog_started = flag(variant);
    /* ZERO: no entity, so none can have expired (null). */
    supervision->entity_count = (variant == ZERO) ? 0U : WDGM_MAX_ENTITIES;
    supervision->first_expired = (uint8_t)((variant == MAX) ? (WDGM_MAX_ENTITIES - 1U) : 2U);
    make_names(s_entity_names, WDGM_MAX_ENTITIES, "entity", NAME_CHARS);
    for (uint32_t i = 0U; i < WDGM_MAX_ENTITIES; i++) {
        supervision->entities[i].name = s_entity_names[i];
        supervision->entities[i].status =
            (wdgm_local_status_t)pick(variant, WDGM_LOCAL_STATUS_DEACTIVATED, WDGM_LOCAL_STATUS_OK,
                                      WDGM_LOCAL_STATUS_EXPIRED);
    }

    node_update_stats_t *update = &s->update;
    const boot_status_t status =
        (boot_status_t)pick(variant, BOOT_OK, BOOT_E_STATE, BOOT_E_POWER_LOST);

    update->have_handoff = present(variant);
    update->handoff.mode =
        (plat_boot_mode_t)pick(variant, PLAT_BOOT_CONFIRMED, PLAT_BOOT_CONFIRMED, PLAT_BOOT_TRIAL);
    update->handoff.event = (plat_boot_event_t)pick(
        variant, PLAT_BOOT_EVENT_NONE, PLAT_BOOT_EVENT_ROLLBACK, PLAT_BOOT_EVENT_FALLBACK);
    update->handoff.slot = (uint8_t)pick(variant, 0, 1, 0xFF);
    update->handoff.event_slot = (uint8_t)pick(variant, 0, 0, 1);
    update->monitor.state = (update_confirm_state_t)pick(
        variant, UPDATE_CONFIRM_NOT_NEEDED, UPDATE_CONFIRM_CONFIRMING, UPDATE_CONFIRM_FAILED);
    update->monitor.confirm_status = status;

    node_flash_task_stats_t *flash_task = &update->flash_task;

    flash_task->flash = flag(variant);
    flash_task->described = present(variant);
    flash_task->have_record = flag(variant);
    flash_task->confirmed_by_routine = flag(variant);
    flash_task->boot_init_status = status;
    flash_task->confirm_status = status;
    flash_task->active_slot = (uint8_t)pick(variant, 0, 1, BOOT_NO_SLOT);
    flash_task->trial_slot = (uint8_t)pick(variant, 0, 0, 1);
    for (uint32_t kind = 0U; kind < (uint32_t)FLASH_JOB_KINDS; kind++) {
        flash_task->job_status[kind] = status;
        s->diag.backend.last_status[kind] = status;
    }

    s->diag.uds.download.state =
        (uds_dl_state_t)pick(variant, UDS_DL_IDLE, UDS_DL_TRANSFER, UDS_DL_CHECKED);
    /* MAX: 0xFF, a session lib/uds has no name for ("?"). */
    s->diag.session = (uint8_t)pick(variant, 0, UDS_SESSION_PROGRAMMING, 0xFF);
}

static void fill_input(variant_t variant)
{
    s_random = 0x9E3779B97F4A7C15ULL;
    (void)memset(&s_in, 0, sizeof(s_in));
    fill_stats(variant);

    s_in.version = "0.1.0";
    s_in.build_id = "0123456789abcdef0123456789abcdef01234567";
    s_in.kernel = "V11.3.3";
    s_in.stack_instrumented = flag(variant);
    fill(variant, &s_in.elapsed_ns, sizeof(s_in.elapsed_ns));
    fill(variant, &s_in.tick_rate_hz, sizeof(s_in.tick_rate_hz));

    fill(variant, &s_in.tick, sizeof(s_in.tick));
    s_in.tick.mode =
        (posix_tick_mode_t)pick(variant, POSIX_TICK_LOCKED, POSIX_TICK_LOCKED, POSIX_TICK_STOCK);
    s_in.tick.tick_thread_seen = flag(variant);
    s_in.irq_mode =
        (posix_irq_mode_t)pick(variant, POSIX_IRQ_SIGNAL, POSIX_IRQ_SIGNAL, POSIX_IRQ_POLL);
    fill(variant, &s_in.irq, sizeof(s_in.irq));
    fill(variant, &s_in.log_lines_dropped, sizeof(s_in.log_lines_dropped));

    fill(variant, &s_in.retained, sizeof(s_in.retained));
    s_in.retained.cause = (plat_reset_reason_t)pick(
        variant, PLAT_RESET_POWER_ON, PLAT_RESET_IMAGE_FAULT, PLAT_RESET_MALLOC_FAILED);
    s_in.retained.open = flag(variant);
    s_in.retained.verdict = (variant == ZERO) ? "no cell" : "valid";
    s_in.retained.handoff_verdict = (variant == ZERO) ? "none" : "taken";
    fill(variant, &s_in.wdg, sizeof(s_in.wdg));
    s_in.wdg.started = flag(variant);

    s_in.flash_file = flag(variant);
    fill(variant, &s_in.flash, sizeof(s_in.flash));
    s_in.flash.created = flag(variant);
    s_in.flash.cut_fired = flag(variant);

    fill(variant, &s_in.can, sizeof(s_in.can));
    s_in.can.transport = (variant == ZERO) ? "udp" : "socketcan";
    /* MAX: an error state that has no name ("unknown"), and a transport error. */
    s_in.can.transport_error = (variant == ZERO) ? 0 : EIO;
    fill(variant, &s_in.can_host, sizeof(s_in.can_host));

    s_in.stats = &s_stats;
    fill(variant, s_stacks, sizeof(s_stacks));
    for (uint32_t i = 0U; i < NODE_STATS_MAX_TASKS; i++) {
        (void)memcpy(s_stacks[i].name, s_stats.tasks[i].name, sizeof(s_stacks[i].name));
    }
    /* ZERO: the task never reported its stack (-1). The other two: every task but the first
     * did, and one report names no task at all, which the writer leaves out. */
    s_in.stack_count = (variant == ZERO) ? 0U : NODE_STATS_MAX_TASKS;
    s_in.stacks = s_stacks;
    if (variant != ZERO) {
        (void)snprintf(s_stacks[0].name, sizeof(s_stacks[0].name), "no such task");
    }

    fill(variant, &s_in.trace, sizeof(s_in.trace));
    s_in.trace.open = present(variant);
    make_names(s_trace_names, POSIX_TRACE_MAX_TASKS, "traced", NAME_CHARS);
    for (uint32_t task = 0U; task < POSIX_TRACE_MAX_TASKS; task++) {
        /* DISTINCT: gaps in the numbering, as tasks that were never switched in leave. */
        const bool named = (variant == MAX) || ((task % 3U) == 1U);

        s_in.trace_tasks[task] = named ? s_trace_names[task] : NULL;
    }

    fill(variant, s_table, sizeof(s_table));
    s_table[0].name = "periodic";
    s_table[0].mutex = (variant == ZERO) ? NULL : "the_mutex";
    s_table[0].periodic = true;
    s_table[1].name = "sporadic";
    s_table[1].mutex = NULL;
    s_table[1].periodic = false;
    s_in.task_table = s_table;
    s_in.task_table_count = (variant == ZERO) ? 1U : 2U;
    s_in.task_table_description = "the table of the test";
}

/* What the writer writes for the input as it stands. Freed by the caller. */
static char *render(void)
{
    char *text = NULL;
    size_t length = 0U;
    FILE *file = open_memstream(&text, &length);
    bool written = false;

    if (file != NULL) {
        node_stats_json_write(file, &s_in);
        /* And no zero byte in the middle, which the comparisons would stop at. */
        written = (fclose(file) == 0) && (text != NULL) && (strlen(text) == length);
    }

    if (!written) {
        free(text);
        text = NULL;
        TEST_FAIL_MESSAGE("the output was not kept in memory whole");
    }

    return text;
}

static char *read_file(const char *path)
{
    FILE *file = fopen(path, "rb");
    char *text = NULL;
    long size = -1L;

    if (file == NULL) {
        return NULL;
    }

    if (fseek(file, 0L, SEEK_END) == 0) {
        size = ftell(file);
    }

    if ((size >= 0L) && (fseek(file, 0L, SEEK_SET) == 0)) {
        text = malloc((size_t)size + 1U);
        if ((text != NULL) && (fread(text, 1U, (size_t)size, file) == (size_t)size)) {
            text[size] = '\0';
        } else {
            free(text);
            text = NULL;
        }
    }

    (void)fclose(file);
    return text;
}

/* The output for `variant` against <expected dir>/<name>.json, byte for byte. */
static void check_expected(variant_t variant, const char *name)
{
    char path[512];

    fill_input(variant);
    char *actual = render();

    (void)snprintf(path, sizeof(path), "%s/%s.json", NODE_STATS_JSON_EXPECTED_DIR, name);
    char *expected = read_file(path);

    if ((expected == NULL) || (strcmp(expected, actual) != 0)) {
        char actual_path[256];
        char message[1280];
        size_t at = 0U;
        unsigned int line = 1U;
        size_t start = 0U;

        while ((expected != NULL) && (expected[at] != '\0') && (expected[at] == actual[at])) {
            if (actual[at] == '\n') {
                line++;
                start = at + 1U;
            }
            at++;
        }

        (void)snprintf(actual_path, sizeof(actual_path), "%s.actual.json", name);
        FILE *out = fopen(actual_path, "w");

        if (out != NULL) {
            (void)fputs(actual, out);
            (void)fclose(out);
        }

        /* The line of the output where the difference is, up to 160 characters of it. */
        const size_t line_length = strcspn(&actual[start], "\n");

        (void)snprintf(message, sizeof(message), "%s: %s, first at line %u: \"%.*s\" (written: %s)",
                       path, (expected == NULL) ? "cannot be read" : "differs", line,
                       (int)((line_length < 160U) ? line_length : 160U), &actual[start],
                       actual_path);
        free(expected);
        free(actual);
        TEST_FAIL_MESSAGE(message);
    }

    free(expected);
    free(actual);
}

static void test_zeros_and_every_missing_part(void)
{
    check_expected(ZERO, "zero");
}

static void test_every_counter_at_its_largest_value(void)
{
    check_expected(MAX, "max");
}

static void test_every_member_from_its_own_value(void)
{
    check_expected(DISTINCT, "distinct");
}

/* The forms of the missing parts, as node_stats_json.c documents them, stated here once more
 * so that an expected file that took a wrong one over would not go unnoticed. */
static void test_a_missing_part_is_written_as_null_or_false(void)
{
    static const char *const forms[] = {
        "\"transport_error\": null,",
        "\"handoff\": {\"verdict\": \"none\", \"present\": false, \"slot\": null, \"mode\": null, ",
        "\"attempt\": 0, \"image_version\": null, \"image_version_code\": null, ",
        "\"event\": \"NONE\", \"event_slot\": null, ",
        "\"select_write_error\": 0, \"rolled_back\": false},\n",
        "\"described\": false, \"confirms\": 0, ",
        "\"clear_faults_seq\": null}",
        "\"most_recent\": null, ",
        "\"first_expired\": null, ",
        "\"entities\": [\n    ]}",
        "\"trace\": false,\n",
        "\"unknown\": {\"id\": 0, \"slot\": 0, \"cycle_ms\": 0, \"e2e_data_id\": null, ",
        "\"stack_peak_bytes\": -1, \"stack_start_bytes\": -1, \"stack_size_bytes\": -1, ",
        "\"critical_sections\": []}",
    };

    fill_input(ZERO);
    char *text = render();
    const char *absent = NULL;

    for (size_t i = 0U; (i < (sizeof(forms) / sizeof(forms[0]))) && (absent == NULL); i++) {
        if (strstr(text, forms[i]) == NULL) {
            absent = forms[i];
        }
    }

    /* Freed before the verdict: a failed assertion does not return here. */
    free(text);
    TEST_ASSERT_NULL_MESSAGE(absent, absent);
}

/* The tick's counters each in its own member, under its documented name
 * (docs/can-simulation.md): what a test of the tick reads. */
static void test_the_tick_counters_are_their_own_members(void)
{
    fill_input(ZERO);
    s_in.tick.signals_sent = 11U;
    s_in.tick.catch_ups = 22U;
    s_in.tick.dropped_ticks = 33U;
    s_in.tick.give_backs = 44U;
    s_stats.tick_count = 55U;
    char *text = render();
    const bool found = strstr(text, "  \"tick\": {\"mode\": \"locked\", \"rate_hz\": 0, "
                                    "\"count\": 55, \"thread_seen\": false, "
                                    "\"signals_sent\": 11, \"catch_ups\": 22, \"dropped\": 33, "
                                    "\"give_backs\": 44},\n") != NULL;

    free(text);
    TEST_ASSERT_TRUE(found);
}

/* The controller's error state in the "can" member, under each of its names: the expected
 * files hold only "active" (zero.json) and "unknown" (max.json, distinct.json). */
static void test_each_controller_state_is_named(void)
{
    static const char *const forms[] = {
        "    \"state\": \"active\", \"tec\": 0, \"rec\": 0,\n",
        "    \"state\": \"passive\", \"tec\": 0, \"rec\": 0,\n",
        "    \"state\": \"busoff\", \"tec\": 0, \"rec\": 0,\n",
        "    \"state\": \"unknown\", \"tec\": 0, \"rec\": 0,\n",
    };
    const char *absent = NULL;

    TEST_ASSERT_EQUAL_UINT(PLAT_CAN_BUS_OFF + 2U, sizeof(forms) / sizeof(forms[0]));

    for (size_t state = 0U; (state < (sizeof(forms) / sizeof(forms[0]))) && (absent == NULL);
         state++) {
        fill_input(ZERO);
        s_in.can.state = (uint8_t)state;
        char *text = render();

        if (strstr(text, forms[state]) == NULL) {
            absent = forms[state];
        }

        /* Freed before the verdict: a failed assertion does not return here. */
        free(text);
    }

    TEST_ASSERT_NULL_MESSAGE(absent, absent);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_zeros_and_every_missing_part);
    RUN_TEST(test_every_counter_at_its_largest_value);
    RUN_TEST(test_every_member_from_its_own_value);
    RUN_TEST(test_a_missing_part_is_written_as_null_or_false);
    RUN_TEST(test_the_tick_counters_are_their_own_members);
    RUN_TEST(test_each_controller_state_is_named);
    return UNITY_END();
}
