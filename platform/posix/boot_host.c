/* SPDX-License-Identifier: MIT */
/* The parts fcn_boot and fcn_flash share; boot_host.h says what each does. */
#include "boot_host.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int s_log_fd = STDERR_FILENO;

uint64_t boot_host_time_ns(void)
{
    struct timespec now;

    (void)clock_gettime(CLOCK_MONOTONIC, &now);
    return ((uint64_t)now.tv_sec * 1000000000ULL) + (uint64_t)now.tv_nsec;
}

static void log_sink(const char *line, size_t len)
{
    size_t done = 0U;

    while (done < len) {
        const ssize_t n = write(s_log_fd, &line[done], len - done);

        if (n > 0) {
            done += (size_t)n;
        } else if ((n < 0) && (errno == EINTR)) {
            /* try again */
        } else {
            break; /* a log that cannot be written must not stop the boot */
        }
    }
}

bool boot_host_log_open(const char *path, log_level_t level, char *error, size_t error_len)
{
    if (path != NULL) {
        const int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);

        if (fd < 0) {
            (void)snprintf(error, error_len, "cannot open --log-file %s: %s", path,
                           strerror(errno));
            return false;
        }

        s_log_fd = fd;
    }

    log_init(log_sink, boot_host_time_ns, level);
    return true;
}

void boot_host_config(boot_config_t *out, const boot_validator_t *validator)
{
    boot_common_config(out, plat_flash_layout(), plat_flash_device(), validator);
}

void boot_host_handoff(const boot_selection_t *sel, plat_boot_handoff_t *out)
{
    boot_common_handoff(sel, out);
}

const char *boot_host_version_text(uint32_t version, char *text)
{
    return boot_common_version_text(version, text);
}

const char *boot_host_slot_name(uint8_t slot)
{
    return boot_common_slot_name(slot);
}
