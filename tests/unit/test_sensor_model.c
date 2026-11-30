/* SPDX-License-Identifier: MIT */
/*
 * The sensor model (platform/common/sensor_model.h) against readings of the host's model taken
 * before it moved out of platform/posix/posix_sensor.c (Phase 7, M3): the same seed and the same
 * sequence of reads must give the same values, on the host and on the Cortex-M3 in QEMU, whose
 * 64-bit arithmetic is the C library's (__aeabi_uldivmod and the like).
 *
 * GOLDEN holds what plat_sensor.h returned at b1e0ee4 for two seeds: the cells and temperatures
 * read once before any current reading, then after each of 14 current readings among 2002 (the
 * first steps, both sides of every segment boundary of the load profile, and its repeat) the
 * cells and temperatures read once more. FAR holds values far into a run, no sequential run
 * reaches them in reasonable time: computed with the static functions of b1e0ee4's
 * posix_sensor.c itself, included into a scratch program.
 */
#include <stdint.h>

#include "sensor_model.h"
#include "unity.h"

/* A row of GOLDEN without a current reading before it. */
#define NO_CURRENT UINT32_MAX

/* A row of GOLDEN: the reading of the current taken before the row's cells and temperatures, and
 * their number; the values read are the same row of GOLDEN_CELLS and GOLDEN_TEMPS. */
typedef struct {
    uint32_t seed;
    uint32_t current_n;     /* the current reading taken before this row, or NO_CURRENT */
    int32_t current_ma;     /* its value */
    uint32_t n;             /* the number of this cell and temperature reading */
    uint32_t current_reads; /* current readings taken before the cells were read */
} golden_t;

static const golden_t GOLDEN[] = {
    {0x00000001U, NO_CURRENT, 0, 0U, 0U},     {0x00000001U, 0U, 1945, 1U, 1U},
    {0x00000001U, 1U, 1965, 2U, 2U},          {0x00000001U, 2U, 2057, 3U, 3U},
    {0x00000001U, 299U, 1852, 4U, 300U},      {0x00000001U, 300U, 45087, 5U, 301U},
    {0x00000001U, 1099U, 44936, 6U, 1100U},   {0x00000001U, 1100U, 159952, 7U, 1101U},
    {0x00000001U, 1249U, 159999, 8U, 1250U},  {0x00000001U, 1250U, 45056, 9U, 1251U},
    {0x00000001U, 1699U, 45054, 10U, 1700U},  {0x00000001U, 1700U, -80076, 11U, 1701U},
    {0x00000001U, 1999U, -80012, 12U, 2000U}, {0x00000001U, 2000U, 1976, 13U, 2001U},
    {0x00000001U, 2001U, 1982, 14U, 2002U},   {0xDEADBEEFU, NO_CURRENT, 0, 0U, 0U},
    {0xDEADBEEFU, 0U, 1973, 1U, 1U},          {0xDEADBEEFU, 1U, 1955, 2U, 2U},
    {0xDEADBEEFU, 2U, 2003, 3U, 3U},          {0xDEADBEEFU, 299U, 1944, 4U, 300U},
    {0xDEADBEEFU, 300U, 44897, 5U, 301U},     {0xDEADBEEFU, 1099U, 45088, 6U, 1100U},
    {0xDEADBEEFU, 1100U, 160076, 7U, 1101U},  {0xDEADBEEFU, 1249U, 159956, 8U, 1250U},
    {0xDEADBEEFU, 1250U, 45066, 9U, 1251U},   {0xDEADBEEFU, 1699U, 44951, 10U, 1700U},
    {0xDEADBEEFU, 1700U, -80069, 11U, 1701U}, {0xDEADBEEFU, 1999U, -80047, 12U, 2000U},
    {0xDEADBEEFU, 2000U, 1885, 13U, 2001U},   {0xDEADBEEFU, 2001U, 1992, 14U, 2002U},
};

static const uint16_t GOLDEN_CELLS[][BMS_CELLS] = {
    {3698U, 3693U, 3702U, 3693U, 3696U, 3698U, 3692U, 3697U},
    {3698U, 3693U, 3701U, 3691U, 3698U, 3699U, 3693U, 3698U},
    {3698U, 3696U, 3703U, 3691U, 3696U, 3701U, 3694U, 3697U},
    {3698U, 3694U, 3702U, 3690U, 3697U, 3699U, 3693U, 3698U},
    {3697U, 3696U, 3701U, 3692U, 3696U, 3700U, 3692U, 3698U},
    {3620U, 3614U, 3626U, 3602U, 3616U, 3615U, 3615U, 3609U},
    {3621U, 3611U, 3625U, 3598U, 3617U, 3617U, 3618U, 3610U},
    {3415U, 3393U, 3424U, 3359U, 3404U, 3391U, 3409U, 3379U},
    {3412U, 3393U, 3423U, 3360U, 3404U, 3392U, 3409U, 3380U},
    {3619U, 3612U, 3625U, 3602U, 3617U, 3617U, 3617U, 3610U},
    {3622U, 3613U, 3626U, 3601U, 3617U, 3615U, 3616U, 3609U},
    {3846U, 3849U, 3846U, 3865U, 3846U, 3859U, 3840U, 3863U},
    {3845U, 3849U, 3845U, 3864U, 3848U, 3859U, 3840U, 3861U},
    {3700U, 3692U, 3701U, 3692U, 3696U, 3700U, 3694U, 3698U},
    {3700U, 3693U, 3703U, 3692U, 3696U, 3697U, 3694U, 3697U},
    {3697U, 3693U, 3701U, 3691U, 3697U, 3698U, 3693U, 3696U},
    {3697U, 3692U, 3700U, 3690U, 3697U, 3699U, 3693U, 3697U},
    {3699U, 3694U, 3700U, 3691U, 3694U, 3699U, 3694U, 3697U},
    {3700U, 3693U, 3702U, 3692U, 3696U, 3698U, 3692U, 3696U},
    {3697U, 3696U, 3702U, 3693U, 3696U, 3699U, 3695U, 3697U},
    {3621U, 3614U, 3626U, 3600U, 3619U, 3616U, 3616U, 3612U},
    {3621U, 3612U, 3625U, 3600U, 3619U, 3614U, 3615U, 3610U},
    {3414U, 3393U, 3425U, 3359U, 3403U, 3390U, 3410U, 3381U},
    {3416U, 3395U, 3424U, 3361U, 3404U, 3390U, 3411U, 3381U},
    {3621U, 3611U, 3627U, 3598U, 3617U, 3616U, 3615U, 3612U},
    {3621U, 3612U, 3625U, 3600U, 3617U, 3616U, 3616U, 3612U},
    {3845U, 3849U, 3846U, 3863U, 3849U, 3859U, 3840U, 3859U},
    {3846U, 3850U, 3844U, 3865U, 3846U, 3858U, 3843U, 3859U},
    {3697U, 3693U, 3702U, 3689U, 3696U, 3699U, 3692U, 3695U},
    {3699U, 3694U, 3700U, 3690U, 3697U, 3698U, 3691U, 3696U},
};

static const int16_t GOLDEN_TEMPS[][BMS_TEMPS] = {
    {249, 248, 257, 246}, {250, 249, 256, 245}, {250, 247, 257, 247}, {253, 250, 256, 246},
    {251, 249, 255, 244}, {253, 247, 257, 246}, {250, 249, 255, 247}, {251, 250, 257, 247},
    {250, 249, 256, 245}, {250, 249, 256, 243}, {251, 247, 255, 244}, {251, 250, 255, 246},
    {249, 246, 255, 245}, {252, 250, 257, 245}, {252, 248, 258, 245}, {250, 250, 257, 246},
    {251, 248, 257, 247}, {251, 248, 254, 246}, {252, 248, 258, 245}, {250, 246, 257, 245},
    {250, 247, 254, 244}, {251, 249, 255, 245}, {251, 246, 257, 246}, {250, 248, 256, 247},
    {251, 247, 258, 246}, {252, 248, 254, 245}, {250, 249, 257, 245}, {251, 247, 255, 245},
    {253, 249, 254, 247}, {251, 247, 256, 244},
};

_Static_assert((sizeof(GOLDEN_CELLS) / sizeof(GOLDEN_CELLS[0])) ==
                   (sizeof(GOLDEN) / sizeof(GOLDEN[0])),
               "one row of cells per row");
_Static_assert((sizeof(GOLDEN_TEMPS) / sizeof(GOLDEN_TEMPS[0])) ==
                   (sizeof(GOLDEN) / sizeof(GOLDEN[0])),
               "one row of temperatures per row");

typedef struct {
    uint32_t seed;
    uint64_t n;
    int32_t current_ma;
    int32_t cell4_at_peak_mv;   /* cell index 3 with a true current of 160000 mA */
    int32_t cell4_at_charge_mv; /* and of -80000 mA */
    int32_t temp3_dc;           /* sensor index 2 */
} far_t;

static const far_t FAR[] = {
    {0x00000000U, 0x00000000FFFFFFFFULL, 45006, 3361, 3865, 257},
    {0x00000000U, 0x0000000100000000ULL, 45002, 3360, 3864, 255},
    {0x00000000U, 0x0000010000000007ULL, -80028, 3357, 3861, 258},
    {0x00000000U, 0xFFFFFFFFFFFFFFFEULL, 45099, 3359, 3863, 257},
    {0xFFFFFFFFU, 0x00000000FFFFFFFFULL, 44881, 3360, 3864, 256},
    {0xFFFFFFFFU, 0x0000000100000000ULL, 44962, 3358, 3862, 257},
    {0xFFFFFFFFU, 0x0000010000000007ULL, -80049, 3358, 3862, 254},
    {0xFFFFFFFFU, 0xFFFFFFFFFFFFFFFEULL, 44983, 3359, 3863, 256},
};

void setUp(void)
{
}

void tearDown(void)
{
}

/* Every value of GOLDEN, through the model's functions as the host's read functions call them:
 * the current with its reading's number, the cells with the true current after the current
 * readings taken so far. */
static void test_the_readings_are_those_of_the_host_model_before_the_move(void)
{
    for (uint32_t r = 0U; r < (sizeof(GOLDEN) / sizeof(GOLDEN[0])); r++) {
        const golden_t *g = &GOLDEN[r];
        const int32_t true_current = sensor_model_true_current_ma(g->current_reads);

        if (g->current_n != NO_CURRENT) {
            TEST_ASSERT_EQUAL_INT32_MESSAGE(
                g->current_ma, sensor_model_current_ma(g->seed, g->current_n), "the current");
        }

        for (uint32_t i = 0U; i < BMS_CELLS; i++) {
            TEST_ASSERT_EQUAL_INT32_MESSAGE((int32_t)GOLDEN_CELLS[r][i],
                                            sensor_model_cell_mv(g->seed, i, g->n, true_current),
                                            "a cell");
        }

        for (uint32_t i = 0U; i < BMS_TEMPS; i++) {
            TEST_ASSERT_EQUAL_INT32_MESSAGE((int32_t)GOLDEN_TEMPS[r][i],
                                            sensor_model_temp_dc(g->seed, i, g->n),
                                            "a temperature");
        }
    }
}

static void test_readings_far_into_a_run_are_those_of_the_host_model_before_the_move(void)
{
    for (uint32_t r = 0U; r < (sizeof(FAR) / sizeof(FAR[0])); r++) {
        const far_t *f = &FAR[r];

        TEST_ASSERT_EQUAL_INT32(f->current_ma, sensor_model_current_ma(f->seed, f->n));
        TEST_ASSERT_EQUAL_INT32(f->cell4_at_peak_mv,
                                sensor_model_cell_mv(f->seed, 3U, f->n, 160000));
        TEST_ASSERT_EQUAL_INT32(f->cell4_at_charge_mv,
                                sensor_model_cell_mv(f->seed, 3U, f->n, -80000));
        TEST_ASSERT_EQUAL_INT32(f->temp3_dc, sensor_model_temp_dc(f->seed, 2U, f->n));
    }
}

/* The true current follows the profile: step 0 before the first reading, then the step of the
 * latest reading, the segment boundaries included, repeating every SENSOR_MODEL_PROFILE_STEPS. */
static void test_the_true_current_is_the_profile_at_the_latest_reading(void)
{
    static const struct {
        uint64_t reads;
        int32_t current_ma;
    } cases[] = {{0U, 2000},     {1U, 2000},      {300U, 2000},           {301U, 45000},
                 {1100U, 45000}, {1101U, 160000}, {1250U, 160000},        {1251U, 45000},
                 {1700U, 45000}, {1701U, -80000}, {2000U, -80000},        {2001U, 2000},
                 {2301U, 45000}, {4001U, 2000},   {0x100000000ULL, 45000}};

    for (uint32_t i = 0U; i < (sizeof(cases) / sizeof(cases[0])); i++) {
        TEST_ASSERT_EQUAL_INT32(cases[i].current_ma, sensor_model_true_current_ma(cases[i].reads));
    }
}

/* The noise stays within its amplitude around the model's value, and the same seed, channel and
 * number give the same value again: no state is kept between calls. */
static void test_the_noise_is_bounded_and_the_model_has_no_state(void)
{
    for (uint64_t n = 0U; n < 3000U; n++) {
        const int32_t current = sensor_model_current_ma(7U, n);
        const int32_t profile = sensor_model_true_current_ma(n + 1U);

        TEST_ASSERT_INT32_WITHIN(150, profile, current);
        TEST_ASSERT_EQUAL_INT32(current, sensor_model_current_ma(7U, n));
        TEST_ASSERT_INT32_WITHIN(2, 3702, sensor_model_cell_mv(7U, 0U, n, 0));
        TEST_ASSERT_INT32_WITHIN(2, 245, sensor_model_temp_dc(7U, 3U, n));
    }
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_the_readings_are_those_of_the_host_model_before_the_move);
    RUN_TEST(test_readings_far_into_a_run_are_those_of_the_host_model_before_the_move);
    RUN_TEST(test_the_true_current_is_the_profile_at_the_latest_reading);
    RUN_TEST(test_the_noise_is_bounded_and_the_model_has_no_state);
    return UNITY_END();
}
