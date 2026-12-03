/* SPDX-License-Identifier: MIT */
/*
 * The measurement front end of the Cortex-M3 build (plat_sensor.h): the host's model
 * (platform/common/sensor_model.h) with the host's default seed, so that reading n of a channel
 * is the value the host's node reads with its default --sensor-seed. The target has no
 * simulation control: every channel follows the model, the front end always answers, never
 * declares a channel invalid and never hangs.
 *
 * The counts of readings are the sensor task's alone (plat_sensor.h: one task only), so they are
 * plain variables.
 */
#include <stdbool.h>
#include <stdint.h>

#include "bms/bms.h"
#include "plat_sensor.h"
#include "sensor_model.h"

/* The host's default seed (POSIX_SENSOR_DEFAULT_SEED in platform/posix/posix_sensor.h). */
#define SENSOR_SEED 1U

static uint64_t s_current_reads;
static uint64_t s_cell_reads;
static uint64_t s_temp_reads;

bool plat_sensor_read_current(int32_t *current_ma, bool *invalid)
{
    *current_ma = sensor_model_current_ma(SENSOR_SEED, s_current_reads);
    *invalid = false;
    s_current_reads++;

    return true;
}

bool plat_sensor_read_cells(uint16_t cell_mv[BMS_CELLS], uint8_t *invalid_mask)
{
    const int32_t current_ma = sensor_model_true_current_ma(s_current_reads);

    for (uint32_t i = 0U; i < BMS_CELLS; i++) {
        /* A model value lies between 3.3 and 3.9 V. */
        cell_mv[i] = (uint16_t)sensor_model_cell_mv(SENSOR_SEED, i, s_cell_reads, current_ma);
    }
    *invalid_mask = 0U;
    s_cell_reads++;

    return true;
}

bool plat_sensor_read_temps(int16_t temp_dc[BMS_TEMPS], uint8_t *invalid_mask)
{
    for (uint32_t i = 0U; i < BMS_TEMPS; i++) {
        /* A model value lies near 25 degC. */
        temp_dc[i] = (int16_t)sensor_model_temp_dc(SENSOR_SEED, i, s_temp_reads);
    }
    *invalid_mask = 0U;
    s_temp_reads++;

    return true;
}
