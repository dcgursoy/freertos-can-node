/* SPDX-License-Identifier: MIT */
/*
 * The watchdog manager's checkpoints reported from several threads while the supervision runs.
 * scripts/test-tsan.sh runs this test under ThreadSanitizer as well, because it creates
 * threads. It is host-only: the target build has no threads. Everything else about the manager
 * is in test_wdgm.c, which runs on both.
 */
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "unity.h"
#include "wdgm/wdgm.h"

static wdgm_state_t s_state;
static wdgm_entity_config_t s_entities[WDGM_MAX_ENTITIES];
static wdgm_config_t s_config;

/* Every entity like the default one: 10 expected, margins 2 and 3, one supervision cycle per
 * reference cycle, `failed_tolerance`; the manager with `expired_tolerance`. */
static void configure(uint8_t entities, uint8_t failed_tolerance, uint8_t expired_tolerance)
{
    for (uint32_t i = 0U; i < WDGM_MAX_ENTITIES; i++) {
        s_entities[i] = (wdgm_entity_config_t){.name = "entity",
                                               .expected_alive = 10U,
                                               .min_margin = 2U,
                                               .max_margin = 3U,
                                               .reference_cycle = 1U,
                                               .failed_tolerance = failed_tolerance};
    }

    s_config = (wdgm_config_t){
        .entities = s_entities, .entity_count = entities, .expired_tolerance = expired_tolerance};
}

void setUp(void)
{
    configure(1U, 0U, 0U);
    (void)memset(&s_state, 0, sizeof(s_state));
}

void tearDown(void)
{
}

/* ------------------------------------------------------------------------------------------
 * Checkpoints from several threads
 * ---------------------------------------------------------------------------------------- */

#define REPORTERS          4U
#define REPORTS_PER_THREAD 200000U

/* Reporters 0 and 1 share entity 0, reporters 2 and 3 have entities 1 and 2 of their own: the
 * counter must take several writers at once as well as the examination. */
static uint8_t s_reporter_entity[REPORTERS] = {0U, 0U, 1U, 2U};

static atomic_uint s_reporters_done;

/* cppcheck-suppress constParameterCallback ; the signature is pthread_create's */
static void *reporter(void *arg)
{
    const uint8_t entity = *(const uint8_t *)arg;
    void *result = NULL;

    for (uint32_t i = 0U; (i < REPORTS_PER_THREAD) && (result == NULL); i++) {
        if (!wdgm_checkpoint(&s_state, entity)) {
            result = &s_reporters_done; /* any non-NULL value: a refused checkpoint */
        }
    }

    (void)atomic_fetch_add(&s_reporters_done, 1U);
    return result;
}

/* While four threads report 200,000 indications each, this thread runs supervision cycles as
 * fast as it can, and adds up what each examination counted. Every indication is counted by
 * exactly one examination: the sums equal what was reported, none lost and none twice. (A
 * plain load and store in place of the atomic exchange loses indications that come between
 * the two; ThreadSanitizer, scripts/test-tsan.sh, reports any non-atomic access to the
 * counter.) */
static void test_checkpoints_from_several_threads_are_each_counted_once(void)
{
    pthread_t threads[REPORTERS];
    uint64_t examined[3] = {0U};

    configure(3U, UINT8_MAX, UINT8_MAX);

    for (uint32_t i = 0U; i < 3U; i++) {
        s_entities[i].expected_alive = 1U;
        s_entities[i].min_margin = 0U;
        s_entities[i].max_margin = UINT16_MAX;
    }

    TEST_ASSERT_TRUE(wdgm_init(&s_state, &s_config));
    atomic_store(&s_reporters_done, 0U);

    for (uint32_t i = 0U; i < REPORTERS; i++) {
        TEST_ASSERT_EQUAL_INT(0,
                              pthread_create(&threads[i], NULL, reporter, &s_reporter_entity[i]));
    }

    while (atomic_load(&s_reporters_done) < REPORTERS) {
        (void)wdgm_main_function(&s_state, &s_config);

        for (uint32_t e = 0U; e < 3U; e++) {
            examined[e] += s_state.entity[e].last_count;
        }
    }

    for (uint32_t i = 0U; i < REPORTERS; i++) {
        void *result = &s_reporters_done;

        TEST_ASSERT_EQUAL_INT(0, pthread_join(threads[i], &result));
        TEST_ASSERT_NULL(result);
    }

    /* One more cycle takes what came after the last examination. */
    (void)wdgm_main_function(&s_state, &s_config);

    for (uint32_t e = 0U; e < 3U; e++) {
        examined[e] += s_state.entity[e].last_count;
    }

    TEST_ASSERT_EQUAL_UINT64(2ULL * REPORTS_PER_THREAD, examined[0]);
    TEST_ASSERT_EQUAL_UINT64(REPORTS_PER_THREAD, examined[1]);
    TEST_ASSERT_EQUAL_UINT64(REPORTS_PER_THREAD, examined[2]);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_checkpoints_from_several_threads_are_each_counted_once);
    return UNITY_END();
}
