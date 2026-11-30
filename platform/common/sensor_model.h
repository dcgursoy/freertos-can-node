/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The model of the measurement front end (plat_sensor.h) as pure functions: what reading n of a
 * channel is, from the seed, the channel and n alone. docs/sensor-model.md describes it for the
 * reader of a result; the platform that serves plat_sensor.h counts the readings, applies the
 * faults of simulation control and calls these functions for the model's values
 * (platform/posix/posix_sensor.c on the host).
 *
 * THE MODEL.
 *   current        the load profile, one step per current reading, repeating every 2000
 *                  readings (20 s at the sensor task's 10 ms per reading), plus noise of up to
 *                  +-150 mA;
 *   cell n         its open-circuit voltage minus the current times its internal resistance,
 *                  rounded to the nearest mV, plus noise of up to +-2 mV. The current is the
 *                  profile's value (the true current, not the noisy reading) at the latest
 *                  current reading, or at step 0 before the first one
 *                  (sensor_model_true_current_ma());
 *   temperature n  a fixed value per sensor plus noise of up to +-0.2 degC.
 * The noise is triangular, the sum of two uniform draws, which makes the middle values more
 * likely than the extremes, as with real converter noise. Reading n of channel c is SplitMix64's
 * output number n + 1 (Steele, Lea and Flood, 2014) for a key made from the seed and c, which
 * takes the place of SplitMix64's seed: the key plus n + 1 times its constant step, through its
 * mixing function. Nothing else enters the draw.
 *
 * Pure C11 with 64-bit integer arithmetic only (no floating point, no clock, no state): built by
 * both platforms and unit-tested on the host and on the Cortex-M3 in QEMU against readings taken
 * from the host's model before it moved here (tests/unit/test_sensor_model.c).
 */
#ifndef FCN_SENSOR_MODEL_H
#define FCN_SENSOR_MODEL_H

#include <stdint.h>

#include "bms/bms.h"

/** The channels, numbered as the noise's key takes them (and as the host's status reply lists
 *  them): the current, then the cells, then the temperatures. */
#define SENSOR_MODEL_CH_CURRENT    0U
#define SENSOR_MODEL_CH_FIRST_CELL 1U
#define SENSOR_MODEL_CH_FIRST_TEMP (1U + BMS_CELLS)
#define SENSOR_MODEL_CHANNELS      (1U + BMS_CELLS + BMS_TEMPS)

/** Current readings in one pass of the load profile. */
#define SENSOR_MODEL_PROFILE_STEPS 2000U

/** The model's value of current reading `n` (from 0) for `seed`, in mA. */
int32_t sensor_model_current_ma(uint32_t seed, uint64_t n);

/** The true current the cells see after `current_reads` current readings: the profile at the
 *  latest of them, or at step 0 before the first one; in mA, without noise. */
int32_t sensor_model_true_current_ma(uint64_t current_reads);

/** The model's value of reading `n` of cell `cell` (0 to BMS_CELLS - 1) for `seed`, in mV, with
 *  the true current `current_ma` (sensor_model_true_current_ma()). */
int32_t sensor_model_cell_mv(uint32_t seed, uint32_t cell, uint64_t n, int32_t current_ma);

/** The model's value of reading `n` of temperature sensor `sensor` (0 to BMS_TEMPS - 1) for
 *  `seed`, in 0.1 degC. */
int32_t sensor_model_temp_dc(uint32_t seed, uint32_t sensor, uint64_t n);

#endif /* FCN_SENSOR_MODEL_H */
