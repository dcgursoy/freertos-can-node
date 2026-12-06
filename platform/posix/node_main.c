/* SPDX-License-Identifier: MIT */
/*
 * Host entry point of the node: parses the command line, brings up the POSIX platform layer
 * and the simulated hardware, starts the application and, after an orderly stop, writes the
 * run's statistics as JSON (node_stats_json.h).
 *
 * Everything here runs on the main thread before the scheduler starts or after it has ended,
 * which is why stdio streams are used freely; tasks never write to one.
 */
#include <errno.h>
#include <getopt.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "FreeRTOS.h"
#include "task.h"

#include "app.h"
#include "app_tasks.h"
#include "build_id.h"
#include "can_backend.h"
#include "node_stats_json.h"
#include "plat_can.h"
#include "posix_flash.h"
#include "posix_job.h"
#include "posix_platform.h"
#include "posix_retained.h"
#include "posix_sensor.h"
#include "posix_sim.h"
#include "posix_trace.h"

#ifndef FCN_VERSION
#define FCN_VERSION "unknown"
#endif

/* Whether the build has a sanitizer that adds to every stack frame (AddressSanitizer's
 * redzones, ThreadSanitizer's calls into its runtime). The stack figures of such a build are
 * not those of the code, and the statistics say so ("stack_instrumented"). */
#if defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_THREAD__)
#define STACK_INSTRUMENTED true
#else
#define STACK_INSTRUMENTED false
#endif

#define DEFAULT_CAN_SPEC "udp"
#define DEFAULT_BITRATE  500000U
#define MAX_BITRATE      PLAT_CAN_MAX_BITRATE

typedef struct {
    posix_config_t platform;
    app_config_t app;
    const char *stats_path;
    const char *retained_path; /* NULL: no retained cell, every start is a power-on */
    const char *flash_path;    /* NULL: no flash, plat_flash_device() is NULL */
    bool flash_cut_given;      /* --flash-cut: flash_cut is armed for this run */
    posix_flash_cut_t flash_cut;
    uint32_t flash_hang; /* --flash-hang: the program or erase that hangs; 0: none */
    const char *can_spec;
    const char *can_fault;  /* --can-fault: the bus fault in force from the start; NULL: none */
    const char *trace_path; /* --trace-file: the host-only trace (posix_trace.h); NULL: none */
    uint32_t trace_events;
    uint32_t bitrate;
    uint32_t sensor_seed;
    uint16_t sim_port;
} node_options_t;

static void print_usage(const char *program)
{
    (void)printf("usage: %s [options]\n"
                 "  --can SPEC             CAN transport: udp[:<base port>] (default, port %u) or\n"
                 "                         socketcan:<interface>, for example socketcan:vcan0\n"
                 "  --bitrate N            bit rate of the modelled bus in bit/s (default %u);\n"
                 "                         0 switches the bus model's pacing off\n"
                 "  --sim-port N           serve simulation control (fault injection) on UDP\n"
                 "                         port N of the loopback interface (default: off);\n"
                 "                         its can.trace reads a host-only trace of the CAN\n"
                 "                         controller's bus offs and recoveries, with the\n"
                 "                         model's and the host's times (docs/can-simulation.md)\n"
                 "  --can-fault FAULT      a fault of the bus in force from the start, as\n"
                 "                         simulation control's can.fault applies one: none\n"
                 "                         (default), short, dominant or noack\n"
                 "  --sensor-seed N        seed of the sensor model's noise, 0 to 4294967295\n"
                 "                         (default %u); the same seed gives the same readings\n"
                 "  --duration-s N         stop after N seconds of tick time (default and 0: run\n"
                 "                         until SIGINT or SIGTERM)\n"
                 "  --stats-json PATH      write run statistics to PATH on an orderly stop\n"
                 "  --retained-file PATH   the retained-RAM cell: the reset cause survives a\n"
                 "                         reset in PATH, which is created if missing; remove\n"
                 "                         it to simulate a power loss (default: no cell, every\n"
                 "                         start is a power-on)\n"
                 "  --flash-file PATH      the flash (2 MiB and 8 KiB): PATH is created erased if\n"
                 "                         missing, and one of another size is refused (default:\n"
                 "                         no flash)\n"
                 "  --flash-cut N[:SEED]   cut the supply in the N-th flash program or erase of\n"
                 "                         this run (1 to %u), torn as SEED (0 to 4294967295,\n"
                 "                         default 0) says; the run ends as a power loss (12)\n"
                 "  --flash-hang N         make the N-th flash program or erase of this run hang\n"
                 "                         (1 to %u): its busy flag never clears\n"
                 "  --confirm-periods N    a trial confirms itself after N healthy health periods\n"
                 "                         of %u ms in a row, 1 to 4294967295 (default %u, the\n"
                 "                         product's %u s): a test hook the product does not have\n"
                 "  --tick-mode MODE       locked (default) or stock\n"
                 "  --irq-mode MODE        signal (default) or poll\n"
                 "  --log-file PATH        write the log to PATH instead of stderr\n"
                 "  --log-level LEVEL      error, warn, info (default) or debug\n"
                 "  --trace-file PATH      record a host-only trace of the scheduler (task\n"
                 "                         switches, releases, xTaskDelayUntil), of the\n"
                 "                         node's CAN frames and of the sensor reads, on\n"
                 "                         CLOCK_MONOTONIC, and write it to PATH on an orderly\n"
                 "                         stop (platform/posix/posix_trace.h, for\n"
                 "                         bench/node_timing.py). It changes nothing the\n"
                 "                         application does; the statistics say what one\n"
                 "                         event cost (\"trace\")\n"
                 "  --trace-events N       room for N events, 1 to %u (default %u), 32\n"
                 "                         bytes each; events beyond it are counted, not\n"
                 "                         recorded\n"
                 "  --version              print the version and the build id (the commit, and a\n"
                 "                         hash of uncommitted changes) and exit; the build id\n"
                 "                         is in the statistics (\"build_id\") and the log too\n"
                 "  --help                 print this text and exit\n"
                 "exit status: 0 after an orderly stop; 1 on a usage or start-up error; %d when\n"
                 "the CAN transport went away while the node ran (the statistics are written);\n"
                 "%d when an orderly stop hung; 10 to 22 for a reset of the node\n"
                 "(platform/include/platform.h)\n",
                 program, (unsigned int)CAN_UDP_DEFAULT_PORT, (unsigned int)DEFAULT_BITRATE,
                 (unsigned int)POSIX_SENSOR_DEFAULT_SEED, (unsigned int)POSIX_FLASH_CUT_MAX,
                 (unsigned int)POSIX_FLASH_CUT_MAX, (unsigned int)APP_HEALTH_PERIOD_MS,
                 (unsigned int)(UPDATE_CONFIRM_AFTER_S * (1000U / APP_HEALTH_PERIOD_MS)),
                 (unsigned int)UPDATE_CONFIRM_AFTER_S, (unsigned int)POSIX_TRACE_MAX_EVENTS,
                 (unsigned int)POSIX_TRACE_DEFAULT_EVENTS, POSIX_EXIT_CAN_TRANSPORT_LOST,
                 POSIX_EXIT_SHUTDOWN_TIMEOUT);
}

static bool parse_log_level(const char *text, log_level_t *out)
{
    static const struct {
        const char *name;
        log_level_t level;
    } table[] = {{"error", LOG_LEVEL_ERROR},
                 {"warn", LOG_LEVEL_WARN},
                 {"info", LOG_LEVEL_INFO},
                 {"debug", LOG_LEVEL_DEBUG}};
    bool found = false;

    for (size_t i = 0U; i < (sizeof(table) / sizeof(table[0])); i++) {
        if (strcmp(text, table[i].name) == 0) {
            *out = table[i].level;
            found = true;
        }
    }

    return found;
}

/* A decimal number of at most `max`, with nothing before or after it. */
static bool parse_number(const char *text, unsigned long max, unsigned long *out)
{
    char *end = NULL;
    bool ok = false;

    if ((text[0] >= '0') && (text[0] <= '9')) {
        const unsigned long value = strtoul(text, &end, 10);

        if ((*end == '\0') && (value <= max)) {
            *out = value;
            ok = true;
        }
    }

    return ok;
}

/* Returns 0 to continue, 1 to exit successfully (--help, --version), 2 on a usage error. */
static int parse_options(int argc, char **argv, node_options_t *options)
{
    enum {
        OPT_DURATION = 1,
        OPT_STATS,
        OPT_TICK,
        OPT_IRQ,
        OPT_LOG_FILE,
        OPT_LOG_LEVEL,
        OPT_CAN,
        OPT_BITRATE,
        OPT_SIM_PORT,
        OPT_CAN_FAULT,
        OPT_SENSOR_SEED,
        OPT_RETAINED,
        OPT_FLASH,
        OPT_FLASH_CUT,
        OPT_FLASH_HANG,
        OPT_CONFIRM_PERIODS,
        OPT_TRACE_FILE,
        OPT_TRACE_EVENTS,
        OPT_VERSION,
        OPT_HELP
    };
    static const struct option long_options[] = {
        {"duration-s", required_argument, NULL, OPT_DURATION},
        {"stats-json", required_argument, NULL, OPT_STATS},
        {"tick-mode", required_argument, NULL, OPT_TICK},
        {"irq-mode", required_argument, NULL, OPT_IRQ},
        {"log-file", required_argument, NULL, OPT_LOG_FILE},
        {"log-level", required_argument, NULL, OPT_LOG_LEVEL},
        {"can", required_argument, NULL, OPT_CAN},
        {"bitrate", required_argument, NULL, OPT_BITRATE},
        {"sim-port", required_argument, NULL, OPT_SIM_PORT},
        {"can-fault", required_argument, NULL, OPT_CAN_FAULT},
        {"sensor-seed", required_argument, NULL, OPT_SENSOR_SEED},
        {"retained-file", required_argument, NULL, OPT_RETAINED},
        {"flash-file", required_argument, NULL, OPT_FLASH},
        {"flash-cut", required_argument, NULL, OPT_FLASH_CUT},
        {"flash-hang", required_argument, NULL, OPT_FLASH_HANG},
        {"confirm-periods", required_argument, NULL, OPT_CONFIRM_PERIODS},
        {"trace-file", required_argument, NULL, OPT_TRACE_FILE},
        {"trace-events", required_argument, NULL, OPT_TRACE_EVENTS},
        {"version", no_argument, NULL, OPT_VERSION},
        {"help", no_argument, NULL, OPT_HELP},
        {NULL, 0, NULL, 0}};
    int result = 0;
    int option;

    while ((result == 0) && ((option = getopt_long(argc, argv, "", long_options, NULL)) != -1)) {
        unsigned long number = 0UL;

        switch (option) {
        case OPT_DURATION:
            if (parse_number(optarg, 86400UL, &number)) {
                options->app.run_seconds = (uint32_t)number;
            } else {
                (void)fprintf(stderr, "invalid --duration-s: %s\n", optarg);
                result = 2;
            }
            break;
        case OPT_STATS:
            options->stats_path = optarg;
            break;
        case OPT_TICK:
            if (strcmp(optarg, "locked") == 0) {
                options->platform.tick_mode = POSIX_TICK_LOCKED;
            } else if (strcmp(optarg, "stock") == 0) {
                options->platform.tick_mode = POSIX_TICK_STOCK;
            } else {
                (void)fprintf(stderr, "invalid --tick-mode: %s\n", optarg);
                result = 2;
            }
            break;
        case OPT_IRQ:
            if (strcmp(optarg, "signal") == 0) {
                options->platform.irq_mode = POSIX_IRQ_SIGNAL;
            } else if (strcmp(optarg, "poll") == 0) {
                options->platform.irq_mode = POSIX_IRQ_POLL;
            } else {
                (void)fprintf(stderr, "invalid --irq-mode: %s\n", optarg);
                result = 2;
            }
            break;
        case OPT_LOG_FILE:
            options->platform.log_path = optarg;
            break;
        case OPT_LOG_LEVEL:
            if (!parse_log_level(optarg, &options->platform.log_level)) {
                (void)fprintf(stderr, "invalid --log-level: %s\n", optarg);
                result = 2;
            }
            break;
        case OPT_CAN:
            options->can_spec = optarg;
            break;
        case OPT_BITRATE:
            if (parse_number(optarg, MAX_BITRATE, &number)) {
                options->bitrate = (uint32_t)number;
            } else {
                (void)fprintf(stderr, "invalid --bitrate: %s (0 to %u)\n", optarg,
                              (unsigned int)MAX_BITRATE);
                result = 2;
            }
            break;
        case OPT_SIM_PORT:
            if (parse_number(optarg, 65535UL, &number)) {
                options->sim_port = (uint16_t)number;
            } else {
                (void)fprintf(stderr, "invalid --sim-port: %s\n", optarg);
                result = 2;
            }
            break;
        case OPT_CAN_FAULT:
            if (posix_can_set_start_fault(optarg)) {
                options->can_fault = optarg;
            } else {
                (void)fprintf(stderr, "invalid --can-fault: %s (none, short, dominant or noack)\n",
                              optarg);
                result = 2;
            }
            break;
        case OPT_SENSOR_SEED:
            if (parse_number(optarg, 4294967295UL, &number)) {
                options->sensor_seed = (uint32_t)number;
            } else {
                (void)fprintf(stderr, "invalid --sensor-seed: %s (0 to 4294967295)\n", optarg);
                result = 2;
            }
            break;
        case OPT_RETAINED:
            options->retained_path = optarg;
            break;
        case OPT_FLASH:
            options->flash_path = optarg;
            break;
        case OPT_FLASH_CUT: {
            char message[200];

            if (posix_flash_parse_cut(optarg, &options->flash_cut, message, sizeof(message))) {
                options->flash_cut_given = true;
            } else {
                (void)fprintf(stderr, "invalid --flash-cut: %s\n", message);
                result = 2;
            }
            break;
        }
        case OPT_FLASH_HANG:
            if (parse_number(optarg, POSIX_FLASH_CUT_MAX, &number) && (number != 0UL)) {
                options->flash_hang = (uint32_t)number;
            } else {
                (void)fprintf(stderr, "invalid --flash-hang: %s (1 to %u)\n", optarg,
                              (unsigned int)POSIX_FLASH_CUT_MAX);
                result = 2;
            }
            break;
        case OPT_CONFIRM_PERIODS:
            if (parse_number(optarg, 4294967295UL, &number) && (number != 0UL)) {
                options->app.confirm_periods = (uint32_t)number;
            } else {
                (void)fprintf(stderr, "invalid --confirm-periods: %s (1 to 4294967295)\n", optarg);
                result = 2;
            }
            break;
        case OPT_TRACE_FILE:
            options->trace_path = optarg;
            break;
        case OPT_TRACE_EVENTS:
            if (parse_number(optarg, POSIX_TRACE_MAX_EVENTS, &number) && (number != 0UL)) {
                options->trace_events = (uint32_t)number;
            } else {
                (void)fprintf(stderr, "invalid --trace-events: %s (1 to %u)\n", optarg,
                              (unsigned int)POSIX_TRACE_MAX_EVENTS);
                result = 2;
            }
            break;
        case OPT_VERSION:
            (void)printf("fcn_node %s (FreeRTOS %s) build %s\n", FCN_VERSION,
                         tskKERNEL_VERSION_NUMBER, fcn_build_id);
            result = 1;
            break;
        case OPT_HELP:
            print_usage(argv[0]);
            result = 1;
            break;
        default:
            print_usage(argv[0]);
            result = 2;
            break;
        }
    }

    if ((result == 0) && (optind < argc)) {
        (void)fprintf(stderr, "unexpected argument: %s\n", argv[optind]);
        result = 2;
    }

    return result;
}

/* Gather what the run left, after the orderly stop, and write it (node_stats_json.h). */
static bool write_stats(const char *path, const node_options_t *options, uint64_t elapsed_ns)
{
    /* Static: the input holds a name per traced task and is too large for a casual stack
     * frame; main() calls this once. */
    static node_stats_json_input_t in;
    plat_stack_info_t stacks[NODE_STATS_MAX_TASKS];
    FILE *file = fopen(path, "w");

    if (file == NULL) {
        return false;
    }

    (void)memset(&in, 0, sizeof(in));
    in.version = FCN_VERSION;
    in.build_id = fcn_build_id;
    in.kernel = tskKERNEL_VERSION_NUMBER;
    in.stack_instrumented = STACK_INSTRUMENTED;
    in.elapsed_ns = elapsed_ns;
    in.tick_rate_hz = (uint32_t)configTICK_RATE_HZ;
    posix_tick_get_stats(&in.tick);
    in.irq_mode = options->platform.irq_mode;
    posix_irq_get_stats(&in.irq);
    in.log_lines_dropped = posix_log_dropped();
    posix_retained_get_info(&in.retained);
    posix_wdg_get_stats(&in.wdg);
    in.flash_file = (options->flash_path != NULL);
    posix_flash_get_info(&in.flash);
    posix_can_get_report(&in.can);
    posix_can_get_stats(&in.can_host);
    in.stats = app_final_stats();
    in.stack_count = plat_stack_report(stacks, NODE_STATS_MAX_TASKS);
    in.stacks = stacks;
    posix_trace_get_info(&in.trace);

    for (uint32_t task = 0U; task < POSIX_TRACE_MAX_TASKS; task++) {
        in.trace_tasks[task] = posix_trace_task_name(task);
    }

    in.task_table = app_task_table(&in.task_table_count);
    in.task_table_description = app_task_table_description();
    node_stats_json_write(file, &in);
    return (fclose(file) == 0);
}

/* True if the node will be able to create or overwrite the file at `path` (NULL: no file).
 * Checked before the run, so that a mistyped path is a start-up error and not a log that
 * quietly goes elsewhere or statistics that are lost after an hour's run. The file itself is
 * not created here: a node that dies before it writes its statistics leaves none. */
static bool output_path_usable(const char *path, const char *option, char *error, size_t error_len)
{
    struct stat info;
    bool usable = true;

    if (path == NULL) {
        return true;
    }

    if (stat(path, &info) == 0) {
        if (S_ISDIR(info.st_mode)) {
            errno = EISDIR;
            usable = false;
        } else {
            usable = (access(path, W_OK) == 0);
        }
    } else if (errno == ENOENT) {
        /* The file does not exist yet: its directory has to, and it has to be writable. */
        char directory[4096];
        const char *slash = strrchr(path, '/');
        const size_t length = (slash == NULL) ? 0U : (size_t)(slash - path);

        if (slash == NULL) {
            usable = (access(".", W_OK | X_OK) == 0);
        } else if (length == 0U) {
            usable = (access("/", W_OK | X_OK) == 0);
        } else if (length >= sizeof(directory)) {
            errno = ENAMETOOLONG;
            usable = false;
        } else {
            (void)memcpy(directory, path, length);
            directory[length] = '\0';
            usable = (access(directory, W_OK | X_OK) == 0);
        }
    } else {
        usable = false;
    }

    if (!usable) {
        (void)snprintf(error, error_len, "cannot write %s %s: %s", option, path, strerror(errno));
    }

    return usable;
}

/* What can be wrong with a configuration whose options each parsed: checked before anything
 * is started but the retained cell, which main() opens first and checks --retained-file for. */
static bool check_configuration(const node_options_t *options, char *error, size_t error_len)
{
    can_backend_spec_t spec;

    if (!can_backend_parse_spec(options->can_spec, &spec, error, error_len)) {
        return false;
    }

    /* The simulation control socket must not be one of the bus's ports. It would take a slot
     * of the bus, receive every frame sent on it, and answer each with an error datagram. */
    if ((spec.kind == CAN_BACKEND_UDP) && (options->sim_port != 0U) &&
        (options->sim_port >= spec.udp_base_port) &&
        ((uint32_t)options->sim_port < ((uint32_t)spec.udp_base_port + CAN_UDP_SLOTS))) {
        (void)snprintf(
            error, error_len, "--sim-port %u is one of the ports of the UDP bus %s (%u to %u)",
            (unsigned int)options->sim_port, options->can_spec, (unsigned int)spec.udp_base_port,
            (unsigned int)spec.udp_base_port + CAN_UDP_SLOTS - 1U);
        return false;
    }

    if (options->flash_cut_given && (options->flash_path == NULL)) {
        (void)snprintf(error, error_len, "--flash-cut needs a flash (--flash-file)");
        return false;
    }

    if ((options->flash_hang != 0U) && (options->flash_path == NULL)) {
        (void)snprintf(error, error_len, "--flash-hang needs a flash (--flash-file)");
        return false;
    }

    if ((options->trace_events != 0U) && (options->trace_path == NULL)) {
        (void)snprintf(error, error_len, "--trace-events needs a trace (--trace-file)");
        return false;
    }

    return output_path_usable(options->platform.log_path, "--log-file", error, error_len) &&
           output_path_usable(options->stats_path, "--stats-json", error, error_len) &&
           output_path_usable(options->trace_path, "--trace-file", error, error_len);
}

/* "sensor.hang on" (posix_sensor.h): the sensor task's read waits as a driver waits for an
 * interrupt that never comes, blocked one tick at a time, so that the tasks below it run. */
static void sensor_wait_one_tick(void)
{
    vTaskDelay(1U);
}

/* "process.hang on" (posix_job.h): the processing task blocks at the end of its pass, one tick
 * at a time, as a task that waits for something that never comes, so that the tasks below it
 * run. */
static void job_wait_one_tick(void)
{
    vTaskDelay(1U);
}

/* A flash operation (posix_flash.h) waits as a driver of a serial NOR waits for the busy flag
 * of its part: it looks once per tick and blocks its task in between, so that the tasks below
 * it run. Called again until the operation's modelled time has passed. Before the scheduler
 * runs there is no task to block: the main thread sleeps for a millisecond instead. */
static void flash_wait_one_tick(void)
{
    if (xTaskGetSchedulerState() == taskSCHEDULER_RUNNING) {
        vTaskDelay(1U);
    } else {
        const struct timespec nap = {0, 1000000L};

        (void)nanosleep(&nap, NULL);
    }
}

int main(int argc, char **argv)
{
    node_options_t options;
    char error[1024] = {0}; /* room for a message that quotes a long path */
    int status;

    (void)memset(&options, 0, sizeof(options));
    options.platform.tick_mode = POSIX_TICK_LOCKED;
    options.platform.irq_mode = POSIX_IRQ_SIGNAL;
    options.platform.log_level = LOG_LEVEL_INFO;
    options.can_spec = DEFAULT_CAN_SPEC;
    options.bitrate = DEFAULT_BITRATE;
    options.sensor_seed = POSIX_SENSOR_DEFAULT_SEED;

    status = parse_options(argc, argv, &options);

    if (status != 0) {
        return (status == 1) ? EXIT_SUCCESS : EXIT_FAILURE;
    }

    /* The retained cell is read first, as a target's start-up code reads its no-init RAM
     * before anything else runs, so that even a reset during start-up is recorded. First also
     * before the checks below: a node that ends at one of them has still taken the
     * bootloader's hand-off out of the cell, where a later start without the bootloader would
     * find it (plat_retained.h, THE REMAINING WINDOW). Only a command line that does not parse
     * (which may not even name the cell) ends the node before the open. */
    if (!output_path_usable(options.retained_path, "--retained-file", error, sizeof(error)) ||
        !posix_retained_open(options.retained_path, error, sizeof(error))) {
        (void)fprintf(stderr, "fcn_node: %s\n", error);
        return EXIT_FAILURE;
    }

    /* A test harness passes its process id here so that no node is left behind when the
     * harness dies: the kernel is asked to kill the node when its parent exits. The request
     * only covers a parent that is still alive when it is made, hence the check after it: if
     * the harness died before this point, the node already has another parent and ends here. */
    const char *const harness = getenv("FCN_DIE_WITH_PARENT");

    if (harness != NULL) {
        (void)prctl(PR_SET_PDEATHSIG, SIGKILL);

        if ((long)getppid() != strtol(harness, NULL, 10)) {
            posix_retained_close();
            return EXIT_FAILURE;
        }
    }

    if (!check_configuration(&options, error, sizeof(error))) {
        (void)fprintf(stderr, "fcn_node: %s\n", error);
        posix_retained_close();
        return EXIT_FAILURE;
    }

    /* The flash is part of the board as well: a file of the wrong size is a start-up error,
     * before anything runs. Without --flash-file the run has no flash and nothing changes. */
    if (!posix_flash_open(options.flash_path, NULL, error, sizeof(error))) {
        (void)fprintf(stderr, "fcn_node: %s\n", error);
        posix_retained_close();
        return EXIT_FAILURE;
    }

    posix_flash_set_wait(flash_wait_one_tick);

    if (options.flash_cut_given) {
        posix_flash_arm_cut(&options.flash_cut);
    }

    posix_flash_arm_hang(options.flash_hang);

    /* The host-only trace before anything that it records starts: the sensor model, the CAN
     * hardware thread, the tasks and the tick. */
    if ((options.trace_path != NULL) &&
        !posix_trace_open((options.trace_events != 0U) ? options.trace_events
                                                       : POSIX_TRACE_DEFAULT_EVENTS,
                          error, sizeof(error))) {
        (void)fprintf(stderr, "fcn_node: %s\n", error);
        posix_flash_close();
        posix_retained_close();
        return EXIT_FAILURE;
    }

    posix_platform_init(&options.platform);
    LOG_INF("main", "fcn_node %s starting (FreeRTOS %s)", FCN_VERSION, tskKERNEL_VERSION_NUMBER);
    LOG_INF("main", "build %s", fcn_build_id);

    if (options.trace_path != NULL) {
        posix_trace_info_t trace;

        posix_trace_get_info(&trace);
        LOG_INF("main", "host-only trace of up to %lu events, %lu ps per event (--trace-file)",
                (unsigned long)trace.capacity, (unsigned long)trace.cost_ps);
    }

    {
        posix_retained_info_t retained;

        posix_retained_get_info(&retained);
        LOG_INF("main", "reset cause %s (retained cell: %s, %lu resets since power-on)",
                posix_reset_reason_name(retained.cause), retained.verdict,
                (unsigned long)retained.resets);
    }

    if (options.flash_path != NULL) {
        posix_flash_info_t flash;

        /* The path last: a long one is cut off at the end of the line, not the rest. */
        posix_flash_get_info(&flash);

        if (options.flash_cut_given) {
            LOG_INF("main", "flash %s, power cut in program or erase %lu, seed %lu: %s",
                    flash.created ? "created erased" : "opened",
                    (unsigned long)options.flash_cut.operation,
                    (unsigned long)options.flash_cut.seed, options.flash_path);
        } else {
            LOG_INF("main", "flash %s, no power cut: %s",
                    flash.created ? "created erased" : "opened", options.flash_path);
        }

        if (options.flash_hang != 0U) {
            LOG_INF("main", "flash program or erase %lu of this run hangs (--flash-hang)",
                    (unsigned long)options.flash_hang);
        }
    }

    /* The simulated hardware comes up before the application, as a board is powered before
     * its firmware runs. Without a bus there is no node: failing here is a start-up error. The
     * sensor model and the planted jobs (posix_job.h: process.* and health.*) start before the
     * CAN hardware thread, which serves their simulation control commands and may only start
     * once both have registered them. */
    bool hardware_up = posix_sim_open(options.sim_port, error, sizeof(error));

    if (hardware_up) {
        posix_sensor_start(options.sensor_seed);
        posix_sensor_set_wait(sensor_wait_one_tick);
        posix_job_start();
        posix_job_set_wait(job_wait_one_tick);
        hardware_up = posix_can_start(options.can_spec, options.bitrate, error, sizeof(error));
    }

    if (!hardware_up) {
        (void)fprintf(stderr, "fcn_node: %s\n", error);
        posix_sim_close();
        posix_platform_shutdown();
        posix_flash_close();
        posix_retained_close();
        posix_trace_close();
        return EXIT_FAILURE;
    }

    LOG_INF("main", "CAN on %s at %lu bit/s, simulation control %s, sensor seed %lu",
            options.can_spec, (unsigned long)options.bitrate,
            (options.sim_port != 0U) ? "on" : "off", (unsigned long)options.sensor_seed);

    if ((options.can_fault != NULL) && (strcmp(options.can_fault, "none") != 0)) {
        LOG_INF("main", "bus fault %s from the start (--can-fault)", options.can_fault);
    }

    if (options.app.confirm_periods != 0U) {
        LOG_INF("main",
                "a trial confirms itself after %lu healthy health periods (--confirm-periods)",
                (unsigned long)options.app.confirm_periods);
    }

    /* The hooks of the planted jobs: a pass waits only while simulation control has made it
     * hang, and the health task leaves the verdicts in their queue only while it holds them, so
     * without a "process.hang" or "health.hold" command neither changes anything. */
    options.app.end_of_processing_pass = posix_job_end;
    options.app.verdicts_held = posix_job_verdicts_held;
    app_start(&options.app);

    const uint64_t start_ns = plat_time_ns();

    posix_platform_run();

    const uint64_t elapsed_ns = plat_time_ns() - start_ns;

    posix_can_stop();
    /* Every context that records has ended: the tasks, the hardware thread; the tick thread
     * ends with the platform below and records nothing after this. */
    posix_trace_stop();
    posix_sim_close();
    LOG_INF("main", "scheduler stopped");
    posix_platform_shutdown();
    posix_flash_close();
    posix_retained_close();

    bool trace_written = true;

    if (options.trace_path != NULL) {
        trace_written = posix_trace_write(options.trace_path, error, sizeof(error));

        if (!trace_written) {
            (void)fprintf(stderr, "fcn_node: %s\n", error);
        }
    }

    const int transport_error = posix_can_transport_error();
    const bool stats_written =
        (options.stats_path == NULL) || write_stats(options.stats_path, &options, elapsed_ns);

    posix_trace_close();

    if (!stats_written) {
        (void)fprintf(stderr, "cannot write %s\n", options.stats_path);
    }

    /* The run was stopped because the bus went away (posix_can.c): that is what the exit
     * status says, whether or not the statistics could be written. */
    if (transport_error != 0) {
        (void)fprintf(stderr, "fcn_node: the CAN transport %s went away: %s\n", options.can_spec,
                      strerror(transport_error));
        return POSIX_EXIT_CAN_TRANSPORT_LOST;
    }

    return (stats_written && trace_written) ? EXIT_SUCCESS : EXIT_FAILURE;
}
