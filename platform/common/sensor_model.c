/* SPDX-License-Identifier: MIT */
/*
 * The model of the measurement front end: sensor_model.h says what it computes. Moved without a
 * change of arithmetic from platform/posix/posix_sensor.c, which keeps the read counters, the
 * faults, the hang and simulation control.
 */
#include "sensor_model.h"

#include <stddef.h>

/* Noise amplitudes: a reading lies within +-this of the model's value. */
#define CURRENT_NOISE_MA 150U
#define CELL_NOISE_MV    2U
#define TEMP_NOISE_DC    2U

typedef struct {
    uint32_t steps;     /* current readings the segment lasts */
    int32_t current_ma; /* positive: discharging */
} segment_t;

/* The load profile: 2000 steps, 20 s at the sensor task's 10 ms. */
static const segment_t PROFILE[] = {
    {300U, 2000},   /* 3 s at rest: the module's own electronics */
    {800U, 45000},  /* 8 s of steady discharge */
    {150U, 160000}, /* 1.5 s of peak discharge */
    {450U, 45000},  /* 4.5 s of steady discharge */
    {300U, -80000}, /* 3 s of charging (regenerative braking) */
};

#define PROFILE_SEGMENTS (sizeof(PROFILE) / sizeof(PROFILE[0]))

_Static_assert((300U + 800U + 150U + 450U + 300U) == SENSOR_MODEL_PROFILE_STEPS,
               "the segments make up the profile");

/* Open-circuit voltage and internal resistance of each cell, and each sensor's temperature:
 * a little different per channel, as in a real module, so that a value on the wrong channel
 * shows. */
static const int32_t CELL_OCV_MV[] = {3702, 3698, 3705, 3695, 3700, 3703, 3697, 3701};
static const int32_t CELL_RESISTANCE_UOHM[] = {1800, 1900, 1750, 2100, 1850, 1950, 1800, 2000};
static const int32_t TEMP_DC[] = {251, 248, 256, 245};

_Static_assert((sizeof(CELL_OCV_MV) / sizeof(CELL_OCV_MV[0])) == BMS_CELLS, "one OCV per cell");
_Static_assert((sizeof(CELL_RESISTANCE_UOHM) / sizeof(CELL_RESISTANCE_UOHM[0])) == BMS_CELLS,
               "one resistance per cell");
_Static_assert((sizeof(TEMP_DC) / sizeof(TEMP_DC[0])) == BMS_TEMPS, "one value per sensor");

/* SplitMix64's mixing function: a bijection of 64-bit values that spreads every input bit over
 * the whole output. */
static uint64_t mix64(uint64_t value)
{
    uint64_t z = value;

    z = (z ^ (z >> 30U)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27U)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31U);
}

/* The noise of reading n of channel `channel`: triangular in -amplitude..+amplitude. */
static int32_t noise(uint32_t seed, uint32_t channel, uint64_t n, uint32_t amplitude)
{
    /* The key differs for every pair of seed and channel, since mix64 is a bijection. */
    const uint64_t key = mix64(((uint64_t)seed << 32U) | (uint64_t)channel);
    const uint64_t z = mix64(key + ((n + 1U) * 0x9E3779B97F4A7C15ULL));
    const uint64_t span = (uint64_t)amplitude + 1U;
    const uint64_t first = (z & 0xFFFFFFFFULL) % span;
    const uint64_t second = (z >> 32U) % span;
    const uint64_t sum = first + second; /* at most 2 x amplitude */

    return (int32_t)sum - (int32_t)amplitude;
}

/* The profile's current at `step`. */
static int32_t profile_current_ma(uint64_t step)
{
    uint64_t left = step % SENSOR_MODEL_PROFILE_STEPS;
    size_t segment = 0U;

    while ((segment < (PROFILE_SEGMENTS - 1U)) && (left >= PROFILE[segment].steps)) {
        left -= PROFILE[segment].steps;
        segment++;
    }

    return PROFILE[segment].current_ma;
}

/* numerator / denominator rounded to the nearest integer, a half away from zero; denominator
 * > 0. */
static int64_t divide_rounded(int64_t numerator, int64_t denominator)
{
    const int64_t half = denominator / 2;

    return (numerator >= 0) ? ((numerator + half) / denominator)
                            : -((half - numerator) / denominator);
}

int32_t sensor_model_current_ma(uint32_t seed, uint64_t n)
{
    return profile_current_ma(n) + noise(seed, SENSOR_MODEL_CH_CURRENT, n, CURRENT_NOISE_MA);
}

int32_t sensor_model_true_current_ma(uint64_t current_reads)
{
    return profile_current_ma((current_reads > 0U) ? (current_reads - 1U) : 0U);
}

int32_t sensor_model_cell_mv(uint32_t seed, uint32_t cell, uint64_t n, int32_t current_ma)
{
    /* mA x micro-ohm = 1e-9 V = 1e-6 mV */
    const int64_t drop_mv =
        divide_rounded((int64_t)current_ma * CELL_RESISTANCE_UOHM[cell], 1000000);

    return (int32_t)(CELL_OCV_MV[cell] - drop_mv) +
           noise(seed, SENSOR_MODEL_CH_FIRST_CELL + cell, n, CELL_NOISE_MV);
}

int32_t sensor_model_temp_dc(uint32_t seed, uint32_t sensor, uint64_t n)
{
    return TEMP_DC[sensor] + noise(seed, SENSOR_MODEL_CH_FIRST_TEMP + sensor, n, TEMP_NOISE_DC);
}
