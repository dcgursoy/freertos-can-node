# Measurements

Every figure in the tables of the README's Results section comes from a file in
[results/](../results), written by a bench in [bench/](../bench). This document says, for every
bench, what it measures, exactly how (where each time is taken, by which clock, in which process,
what an interval includes and what it leaves out), under which conditions, how many trials and why
that is enough, what the figure does and does not say about a microcontroller, and the command that
makes it. Each bench's section also gives what its final run measured (**Results.**), read from
results/*.json, the final runs on a committed tree ([the final runs](#the-final-runs)); those
tables take their figures from the same files.

Every figure of the phase-6 benches is a measurement of the FreeRTOS POSIX port, where every
task is a thread of a Linux process on a WSL2 virtual machine of the development laptop. The
figures of [target](#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu) are not: they are
bytes, counts and boot facts of the Cortex-M3 build on QEMU, with no time of the node among them
and one labelled figure of QEMU itself, and its result's note begins with a sentence of its own
that says so in place of the one below (target.py's `PREAMBLE`). Every other result carries this
sentence (`HOST_TIMING_NOTE`, [tools/fcn_tools/results.py](../tools/fcn_tools/results.py)):

> Measured on the FreeRTOS POSIX port, where every task is a thread of a Linux process. Times,
> jitter and latencies are those of the host's scheduler and are not what the same code shows on
> a microcontroller. The contents, orderings and sizes of protocol data, and the frames and bytes
> an exchange takes, do not depend on the host. What happens in a stretch of time does: the jobs
> and frames of a run of fixed length, ticks dropped, jobs released early; and a stall of the
> host past the node's 500 ms watchdog or a 1 s protocol timer fails what the node would have
> passed. Such a failure is never hidden (the bench counts and keeps it, or writes no result),
> and no stall makes a check pass, so a count of 0 failures holds whatever the host did.

and a sentence of the bench's own where its figures say more or less than that.

| bench | what it measures | conditions | default run |
|---|---|---|---|
| [node_timing](#node_timing-latency-and-jitter-cpu-load-stack) | release jitter of the periodic tasks, latency from a sample to the bus and to an observer, periods of the cyclic frames, CPU load per task, stack high-water marks | idle bus, a flood at half the bus, during a download; SocketCAN and UDP | 120 s idle, 120 s flood, 3 downloads, 60 s without the trace, per transport |
| [bus_load](#bus_load-the-load-on-the-bus) | every frame on the bus with its exact length: load per identifier and in all, against the DBC's nominal load | idle bus, during a download; SocketCAN and UDP | 60 s idle and 1 download per transport |
| [bus_off](#bus_off-the-way-into-bus-off-and-the-recovery) | the way into bus off and the recovery, against ISO 11898-1's 1408 bit times; the hold-off and its doubling; what the host adds | a short and 32 destroyed transmissions at 500, 125 and 1000 kbit/s, UDP | 100 trials of each fault per bit rate, and a short held through 7 bus offs per bit rate |
| [isotp_throughput](#isotp_throughput-the-transfer-rate-of-iso-tp-and-uds) | TransferData rate by block size, each block cut into the turns of both sides; the node's longest response; a labelled projection for 2048-byte blocks | idle bus but for the node's telemetry; SocketCAN and UDP | 10 block sizes of 64 blocks, 500 responses, per transport |
| [updates](#updates-end-to-end-and-the-256-kib-image) | updates over the bus end to end, step by step; the download of an image whose payload is 256 KiB | SocketCAN and UDP; the 256 KiB image over SocketCAN | 50 updates over SocketCAN, 10 over UDP, 10 downloads of 256 KiB |
| [power_loss](#power_loss-the-power-loss-campaign) | whether a cut of the supply in any flash operation of an update leaves a state the design does not allow, or a board that cannot boot and be updated again | the real programs, in 8 parallel workers | 1062 trials: every operation of each class cut 8, 4 or 33 times |
| [target](#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu) | on QEMU's Cortex-M3: task stack peaks by two methods and their margins, the main stack's and the bootloader's peaks, heap_4's minimum ever free (when the heap was set up), log drops, CAN counts, sizes against the memory budgets and lib/boot's objects compiled and linked, boot records; an update over the bus and a bus-off in a trial, with the flasher's result, the update monitor and the bridge's counts; one labelled figure of QEMU itself; no time of the node | the node and bootloader of the cm3 build, QEMU without -icount; lib/can's controller model in the guest, its wire on UART1, in W4 and W5 on a UDP CAN bus through the bridge | 5 runs of W1 (60 s of guest time), W2 (a trial that confirms), W3 (a trial rolled back), W4 (an update over the bus) and W5 (a trial through an injected bus-off) |
| [platform_timing](#platform_timing-the-host-mechanisms) | tick accuracy (the stock port and the locked tick), simulated interrupt latency, an interrupt storm | the platform self-test | 4 runs of 10 s and 2 storms of 5 s |

## How every bench works

Every bench is a script `bench/<name>.py`, run from the repository root with the project's
Python ([bench/README.md](../bench/README.md) has the commands). They share one skeleton
([tools/fcn_tools/results.py](../tools/fcn_tools/results.py),
[tools/fcn_tools/runner.py](../tools/fcn_tools/runner.py)), so that every result can be trusted
and repeated in the same way.

**The binaries it measured.** Each host program carries the build id of the tree it was built
from ([platform/common/build_id.h](../platform/common/build_id.h), written by
[cmake/FcnBuildId.cmake](../cmake/FcnBuildId.cmake) at every build). The id is the commit; a
tree with uncommitted changes to tracked files (other than results/), the submodules' included,
adds `-dirty-` and the first 12 hex digits of the git hash of those changes. The node reports
it in `--version`, in a log line at its start and in its statistics (`build_id`); fcn_boot in
`--version` and its log; fcn_flash in `--version`; plat_selftest in every report.

A bench builds the release preset first, unless it is told which binaries to use (`--no-build`,
or `FCN_NODE`, `FCN_BOOT` and `FCN_FLASH_TOOL`); target builds `scripts/build.sh cm3 release` and
reads `FCN_BOOT_CM3` and `FCN_FLASH_TOOL` (its section has the rest). It then refuses to measure (exit status 4) when
one of them does not carry the id of the tree that `fcn_tools.results.tree_build_id()` computes
by the same rule, and when a node that ran (also one started through fcn_boot from a packed
image) reports another one in its statistics. `write_result()` checks again just before and just
after it writes the result, against the provenance it writes, and refuses a binary whose SHA-256
changed while the bench ran. A result therefore names exactly the commit, or the dirty tree, its
binaries were built from. The id covers the tracked files and the submodules: the FreeRTOS
kernel, whose POSIX port the node runs on, and Unity are submodules (third_party/), and one
checked out at another commit than the tree records, or with a tracked file changed in it, makes
the tree dirty, its own diff part of the hash. No untracked file counts, in the tree or in a
submodule, as the build compiles only files that tracked CMakeLists.txt name. The final runs are
made on a committed tree ([bench/run_all.py](../bench/run_all.py) refuses a dirty one), so every
final result names a commit. The verification of phase 6 planted each case and saw the refusal,
with nothing written: binaries built from another tree (exit 4 within a second, before
measuring, for every bench; platform_timing then exit 1, after measuring), a tracked file edited
after the build (exit 4), and a tracked file edited while a bench ran (exit 4 when it came to
write). Since phase 8 platform_timing refuses before it measures as well, with exit 4: it asks its
self-test for the build id (`plat_selftest --version`) as the others ask theirs. The review of
phase 6 added a test of the submodules (tests/python/test_results.py): in a repository made for
the test, a tracked file edited in its submodule, or the submodule checked out at another
commit, gives a dirty id of its own in both implementations of the rule (cmake/FcnBuildId.cmake
and `fcn_tools.results`), and an untracked file in the submodule does not.

**The script that computed it.** The commit a result names is that of the checkout `fcn_tools`
is imported from, and the bench script computes the figures (isotp_throughput.py and updates.py
keep their analysis functions in it). So a bench also refuses to measure (exit status 4)
unless its own script is the file at the same path in that checkout, byte for byte
(`fcn_tools.results.script_mismatch()`, in `require_tree_build()` and `write_result()`). A
script of another checkout (to which the virtual environment's editable install gives this
checkout's `fcn_tools`) or of no checkout is refused, and so is a script git does not track
(it is the file at its path, but the commit and the tracked changes a result names do not hold
it; a script added to the index is part of the dirty tree's id). So the script the result's
`command` names, in the checkout whose commit the result names, is the one that computed it.
platform_timing refuses it as well, before it measures and again when it comes to write
(exit 4), and bench/run_all.py before it starts anything. The bytes are compared, not the
paths: under WSL the same tree is reached through two mounts (/home/dev/fcn and /mnt/c/...). The tests of the review of phase 6 plant a
script of another checkout (tests/python/test_results.py, tests/python/test_run_all.py):
`require_tree_build()` and `write_result()` refuse it, the latter writing nothing,
platform_timing's check (`build_id_mismatch()`) names it, and a copy of bench/run_all.py in
another checkout or in none exits with status 4 before it does anything, `--list` included.
tests/python/test_platform_timing_cli.py runs platform_timing on a stand-in self-test that notes
every run it is asked for: a copy of the bench in another checkout, a self-test of another tree
and one that reports no build id each exit with status 4 without a single run, and the stand-in
of the tree's build is run.

**The host.** Timing benches assume an otherwise idle machine. The 1-minute load average is
read when the bench starts, before its build and before it measures, and is recorded in
`provenance.host` with the one at the end. Above a limit (`--max-load`, default 1.0) the bench
refuses (exit status 3), unless `--allow-loaded` makes it measure and mark the result
`"loaded": true` with the limit; a loaded result is not quoted. This VM (8 logical CPUs) reads
0.0 to 0.4 when idle; a build or a test run of the project shows 2 to 8, and one busy loop adds
1. The load average sees only the processes of the WSL VM, not what Windows runs beside it.

**The result.** `write_result()` writes `results/<name>.json` whole or not at all (a temporary
file renamed over it), with these members in this order: `schema` (`fcn.result/<name>/<version>`);
`provenance` (command, commit, modified files, host, load averages); `host_timing_note`;
`loaded` and `load_limit`; `build` (the tree's id, each binary's path, id and SHA-256, the ids
its runs reported); `config` (every parameter that shapes the numbers: bit rate, transport,
durations, trial counts, seeds, image sizes); `summary` (the figures the README may quote, each
with its unit, which `write_result()` enforces); and the bench's data. Each bench also writes
`<name>.png` with [fcn_tools.plotstyle](../tools/fcn_tools/plotstyle.py), and `--replot`
redraws it from the JSON. A `--quick` run tests the bench in seconds and must be given
`--out DIR`, so that results/ only ever holds full runs.

**Distributions.** A distribution is given as `n`, `min`, `p50`, `p90`, `p99`, `p99_9`, `max`,
`mean` and `stdev` (the sample standard deviation, n − 1), with its unit
(`fcn_tools.results.distribution()`; percentiles by numpy's linear interpolation).

- A percentile p is given only when at least five samples lie beyond it, n·(1 − p) ≥ 5: p50
  needs 10 samples, p90 50, p99 500 and p99.9 5000; below that it is null. With fewer samples
  beyond it, the "percentile" would be one of the largest few values seen, as uncertain as the
  maximum itself.
- The standard deviation needs two samples.
- The samples themselves are kept in the JSON up to 5000 of them; above that a histogram of 200
  equal bins from the smallest to the largest sample, whose counts add up to n (`raw_samples()`).
- A figure pooled over runs of different lengths is pooled, not averaged: frames over the total
  window, running time over the total time.
- Every figure is computed by a function that tests/python tests on constructed data with a
  known answer.

**Running the node.** A bench starts the node as the system tests do (`fcn_tools.runner.Session`):
in a working directory of its own under the build root; on UDP ports of its own
([fcn_tools.ports](../tools/fcn_tools/ports.py)), or on vcan0 under the same lock file the tests
take, so that a bench and a test run never share the interface; directly, or through fcn_boot as
a Board that follows requested resets. It reads the node's statistics after an orderly stop. A
session that ends normally fails when one of its nodes ended without the bench seeing it, did not
stop in order, was reset unexpectedly, or lost a watchdog kick: the same end checks as the tests.
A measurement of a node that went wrong unseen is never written. On every way out (an exception,
Ctrl-C, SIGTERM or SIGHUP to the bench) every node is stopped in order or killed, and the ports
and the interface are released; the node asks the kernel to kill it when the process that
started it dies (PR_SET_PDEATHSIG), which covers a bench killed with SIGKILL.

**The references.** What the bootloader must decide for a flash, and what every flash must
satisfy (`fcn_tools.update_model.expected_boot()` and `check_invariants()`), is written from the
state machine of [docs/update.md](update.md). It reads only the description of the flash that
`fcn_flash info` and the independent decoder fcn_tools.flash agree on, never the code under
test. It moved from the update tests to fcn_tools in phase 6 unchanged, so that the benches and
the tests judge by the same rules. The diagnostic tester (`fcn_tools.tester`) is can-isotp 2.0.7
carrying raw requests, and the flasher is udsoncan 1.26.1 over it.

**Exit statuses.** 0 a result was written; 1 an error (the bench says what; nothing written); 2 a
usage error; 3 a loaded host; 4 a binary that is not the tree's build, or a bench script that
is not the tree's; 5 (power_loss, updates and target only) a result was written that holds a
failed trial or update or a stack margin below 0, which must be looked at; 128 + N the bench was
ended by signal N. bench/run_all.py stops at the first status other than 0.

## The clocks of a run

Three kinds of time appear in the results, and every figure says which it uses.

- **The node's CLOCK_MONOTONIC.** Every time the node or its host layer records (its log, its
  statistics, the host-only traces) is `clock_gettime(CLOCK_MONOTONIC)` of the VM, read in the
  node's process where the event happens. A bench's own times (`time.monotonic()`) are the same
  clock, read in the bench's process, so the two can be subtracted.
- **The kernel's receive time of a frame.** An observer of the bus asks the socket for it
  (SO_TIMESTAMPNS): the moment the frame was queued to the observer's socket, not the moment
  Python read it. On vcan0 that is when the sender's write reached the interface's loopback; on
  the UDP bus when the datagram reached the observer's port. It excludes the observer's own
  wake-up. The kernel gives it on CLOCK_REALTIME, the wall clock.
- **The wall clock steps.** Under WSL2 the VM's wall clock is set from the host's again and
  again; the engineers' pilots saw steps of about a second every half minute or so (once 1.79 s,
  and once over two hours), and the verification's rehearsal about one per node run.
  CLOCK_MONOTONIC never steps. Every bench that uses kernel receive times
  handles the steps, each in its own way below, and counts what it could not use.

`python -m fcn_tools.capture` ([tools/fcn_tools/capture.py](../tools/fcn_tools/capture.py)), the
observer of node_timing and bus_load, is a process of its own (so that it does not miss frames
while the bench's flood thread or the flasher run). After every frame it reads the offset of
CLOCK_REALTIME from CLOCK_MONOTONIC: a MONOTONIC, a REALTIME and a MONOTONIC reading, the
REALTIME one against the middle of the other two, and the time between those two as the
reading's bracket. A frame's time on CLOCK_MONOTONIC is its kernel time less the offset
(`to_monotonic()`):

- A reading with a bracket of at most 2 µs is good. The offset changes only when the wall clock
  steps, so a good reading whose offset differs by more than 2 µs from the last good one marks a
  step.
- A frame read with a good reading takes its own offset. A frame whose reading was interrupted (a
  wider bracket, whose offset can be off by half of it) takes the offset of the next good reading,
  provided the good readings on both sides agree, so that no step lies between them.
- Not trusted, and counted (`frames_time_not_trusted`, `intervals_time_not_trusted`): the frame
  at which a step was seen (it may have arrived before the step); a frame with an interrupted
  reading whose next good reading saw a step, or that has no good reading on one side; a frame
  whose time would come after its own read; and a frame whose time lies before the read at which
  the last step was seen, which covers a backlog of frames read one after the other across a
  step, each with the new offset.
- A capture in which the kernel dropped frames (SO_MEMINFO) or a datagram that is no frame of
  the bus is refused.

Untrusted frames still count for matching and for the counts; they are left out of the timing
figures only. The verification of phase 6 found that the first version of this rule, which left
out every frame with an interrupted reading, dropped most BMS_PackStatus frames (the first frame
after the observer had waited, whose reading is the one most often interrupted), and with them
the p99.9 that the counts below promise; the rule above uses them.

The VM's clock is checked against Windows' outside the benches, with two PowerShell scripts on
the Windows side. clockcheck.ps1 reads CLOCK_MONOTONIC of the guest (/proc/uptime) against
Windows' Stopwatch over 180 s, each reading taken at the midpoint of its wsl call (the ± comes
from the durations of the calls). rate.ps1 has a guest ticker print a line every 0.2 s of guest
time for 90 s, each line stamped by Windows on arrival, which gives the rate over the whole span
and at the median step.

- Before the final runs, on 2026-11-28, each on a freshly restarted VM on AC power (the guest's
  clocksource tsc): from 05:49:34 to 05:54:05, before node_timing and bus_load, clockcheck.ps1
  −0.007 % (±0.071 %), rate.ps1 +0.007 % in all and −0.002 % at the median step; from 07:07:39
  to 07:12:10, before bus_off and the benches after it, −0.034 % (±0.059 %), +0.028 % in all and
  −0.040 % at the median step.
- Over the final runs, with Windows' time logged next to the guest's uptime every minute: from
  05:54:30 to 07:05:38 the guest's uptime advanced 4268.90 s in 4268.91 s of wall time; from
  07:12:19 to 08:06:26 it differed from the wall time by +0.0007 %, and from 08:09:03 to
  09:06:11 by +0.0009 %.
- Before the run of 2026-11-24, kept as a record ([the final runs](#the-final-runs)): at 09:53,
  on battery, +0.003 %; over that run the guest's uptime advanced 8188.65 s in 8189 s.
- Before the first final run, now superseded, on 2026-11-23 from 18:26 to 18:36 (WSL freshly
  restarted, on AC power), with the same two methods: over 180 s, 174.300 s of guest time against
  180.117 s of Windows time, −3.230 % (±0.059 %), with clocksource tsc, and −4.007 % (±0.074 %)
  with hyperv_clocksource_tsc_page, switched to for this test only; the ticker's 449 steps, the
  median guest step 0.2000 s against the median Windows step 0.2007 s (−0.353 %), no Windows
  step over 0.3 s (the longest 0.221 s), and in all 89.800 s of guest time against 93.456 s of
  Windows time, −3.912 %: most of the loss came in short freezes, steps up to about 20 ms longer
  than the guest's. Over that run /proc/uptime advanced 7680 s in 8124 s of wall time, about
  −5.5 %.
- On another boot, on AC power, on 2026-11-24 at 00:44 and 00:50, before an attempt that a lid
  close cut and that wrote no result: −5.75 % and −6.53 %, at a steady rate.

So in the checks before the final runs and over them the guest clock kept Windows' time to
within about 0.04 %, while on the first final run's boot and on another boot on AC power it ran
about 3 to 6.5 % slow. Why it ran slow on those boots is not known. Everything measured runs
inside the VM on its CLOCK_MONOTONIC, so the node, the benches and vcan0 see the same time, and
every figure is in guest time. For the final runs guest time and Windows time agreed; for the
superseded first run they did not, by about 5.5 % over the run. No result corrects for it.

## node_timing: latency and jitter, CPU load, stack

**What it measures.** The timing of the node's own work on the host:

- the release jitter of its periodic tasks, sensor (10 ms) and health (100 ms), and of the
  processing task, which the sensor task's samples release;
- the latency of its data path, from a sample to the frame that carries it on the bus and at an
  observer;
- the period of every cyclic frame on the bus;
- its CPU load per task;
- the stack high-water mark of every task.

It measures each on an idle bus, under a flood of other traffic and during a download, on
SocketCAN (vcan0) and on the UDP bus.

**How: the node's trace.** The release node runs with `--trace-file`
([platform/posix/posix_trace.h](../platform/posix/posix_trace.h)), a host-only trace defined
through the kernel's own trace macros in
[config/posix/FreeRTOSConfig.h](../config/posix/FreeRTOSConfig.h); the kernel and app/ are
unchanged. Every event's time is read with `clock_gettime(CLOCK_MONOTONIC)` where the event
happens. It records:

- every task switch, in `vTaskSwitchContext()`, with whether the task switched out had blocked
  (it was in no ready list) or had been preempted;
- every move of a task to the ready list, in `prvAddTaskToReadyList()`, with the tick count;
- every block in `xTaskDelayUntil()`, with the tick to wake at;
- every frame of the node that the controller model completed, in the CAN hardware thread, with
  the model's end of frame and the time it was written to the transport;
- every sensor read, in `plat_sensor_read_current()`, with the sample's number;
- when every tick was due: posix_tick.c's base (tick k is due at base + (k − 1) ms) and every
  shift of it after a dropped tick.

Records go into a buffer written once before the scheduler starts (32 bytes each, at least
2^20 of them and 30,000 per second of the run) and are written to the file after the run, so the
run does no I/O for the trace; a run that drops a record is refused. The node times the cost of
one record when it opens the trace and reports it with the statistics (`trace.event_cost_ns`):
the fastest of 8 rounds of 4096 records, in a tight loop with the buffer warm, so a best case
that leaves out the moments the host took the thread away and the cache misses of a record made
in the middle of a task's work. Each run's result gives its events per second and the share of
time they would cost at that rate, a lower bound; the control run without the trace is the check
that holds under the run's own conditions, as it lets the periods on the bus and the CPU shares be
compared with and without the trace. Without `--trace-file`, each hook costs one relaxed atomic
load.

**How: the observer.** [The capture](#the-clocks-of-a-run), a raw CAN socket on vcan0 or a
participant of the UDP bus, keeps every frame with its kernel receive time on CLOCK_MONOTONIC.

**The intervals, exactly.**

- *Release jitter* (sensor, health). For each job:
  - its arrival is the due time of the tick its `xTaskDelayUntil()` waited for, on the base in
    force for that tick (see *Ticks given up* below);
  - its release is the moment the kernel made it ready (the tick handler, in the thread the
    tick's signal interrupted);
  - its start is its first switch-in after that;
  - its end is the switch-out at which it blocked;
  - its execution is the time it ran between start and end, the same running intervals
    FreeRTOS's run-time counter counts.

  Release lateness is release − arrival, start lateness is start − arrival, start after release
  is start − release (what the scheduler added once the task was ready, whatever the tick's own
  error against the clock), response is end − arrival, and the period deviation is the interval
  between two consecutive starts minus the period. A job that blocks on the pack mutex in the
  middle is one job.

  A switch is recorded where the kernel decides it, in `vTaskSwitchContext()`. The port then
  hands the processor over by resuming the task's host thread (it signals the thread's condition
  variable and suspends the one that ran), and the thread runs once the host schedules it. That
  hand-over is in neither the start lateness nor the start after release: they end at the
  kernel's decision, which for the sensor task (priority 6, below only can_rx) comes in the same
  tick handler as its release unless can_rx is ready or the scheduler is suspended. It is in the
  job's execution and response instead, as it is in FreeRTOS's own run-time counter, which counts
  between the same switches.
- *Releases before they were due.* posix_tick.c makes up a tick it takes for lost. When that
  tick was only late (pending on the thread of a task that was switched out), the kernel holds
  one tick more than the clock from the moment the late one is taken, and a task released at
  that count is released before its tick was due. The tick thread gives the tick back at the
  next tick boundary: there, before it raises the next tick, it reads the count again and skips
  the raise if the kernel already holds that tick
  ([posix_tick_plan.h](../platform/posix/posix_tick_plan.h)). A late tick can therefore make a
  release early by less than one period, and only in the period in which it was taken; two late
  ticks taken in the same period put the count two ahead, one is given back at each of the two
  boundaries after, and a task released at the second extra tick is released one to two periods
  early. (Until
  [bug 011](bug-log.md#011-a-tick-made-up-for-a-late-one-kept-the-count-a-tick-ahead-of-the-clock)
  was fixed the give-back rarely worked and the count stayed a tick ahead for long stretches.)
  The bench measures this as it is: such a job's release and start lateness are negative and
  stay in the distributions, and the result counts these jobs (`released_before_due`) and, of
  them, those released more than one period and 100 µs early (`EARLY_MARGIN_NS`, room for the
  clock reads), which takes the count two or more ahead (`released_more_than_a_tick_early`); the
  summary gives both for the sensor task (`sensor_released_before_due`,
  `sensor_released_more_than_a_tick_early`, of `sensor_jobs`). Per run it gives the ticks the
  node made up and gave back (`tick_catch_ups`, `tick_give_backs`, next to `tick_dropped`). Start
  after release is not shifted by it, and is the figure for the kernel's own delay (to its
  decision, see above); release and start lateness are the figures for the timing against the
  clock, the tick's error included. The period deviation, between consecutive starts, is not
  shifted by it, but for the two intervals on either side of a job released early.
- *Ticks given up* (`release.<task>.after_drop`). When the kernel takes no tick for several
  periods (the host did not run the task threads, or a task kept a critical section), the tick
  thread makes the missing ticks up one at a time, 100 µs apart, as long as the count trails the
  ticks due by at most `POSIX_TICK_MAX_CATCH_UP_TICKS` (6,
  [posix_tick_plan.h](../platform/posix/posix_tick_plan.h)). A longer lag it gives up, all of it
  but the tick just raised (at least 6 ticks, counted in `runs[].tick_dropped`): it moves the
  base later by as many periods, and from the tick after the ones the kernel had taken every
  tick is due on the moved base. Each job is measured on the base in force for its own tick. On
  the grid before the drop every later job would carry the whole shift, which means nothing for
  any of them but the first. On the shifted grid, though, a job's lateness keeps at most the part
  of such a stall that was caught up, a lag of at most `POSIX_TICK_MAX_CATCH_UP_TICKS` ticks; the
  ticks given up show in the period deviation (between the starts of the jobs on either side of
  the stall) and in `after_drop`. That list holds, per periodic task and over the runs of a
  condition, every job whose tick is due on a later base than the tick of the job before it (for
  the task's first job, than the trace's first base): the first job after one drop or more. For
  each it gives the run (`run`), the base's first tick
  (`first_tick`), the drops since the job before (`drops`, 1 unless a second drop came before
  the task's next job) and the ticks they gave up (`dropped_ticks`), the tick the job waited for
  (`wake_tick`), whether it is in the analysis window and so in the distributions (`in_window`:
  the list covers the whole run, as `tick_dropped` does), and its release and start lateness on
  its own base, as the distributions hold them (`release_lateness_us`, `start_lateness_us`), and
  on the base of the job before (`release_lateness_on_the_base_before_us`,
  `start_lateness_on_the_base_before_us`), larger by exactly `dropped_ticks` periods. The
  summary counts the jobs of the list in the window (`sensor_first_jobs_after_a_drop`,
  `health_first_jobs_after_a_drop`). The processing job that such a sensor job's sample released
  is measured from the same arrival, on the moved base. A drop after a task's last job in the
  trace has no entry, so the `dropped_ticks` of a run's entries add up to its `tick_dropped` or
  less.
- *The tick count against the grid* (`tick_lead`, per condition, over the whole of each run, its
  start included). Every SWITCH and READY event of the trace carries the kernel's tick count,
  and each count is taken at its first sight
  ([fcn_tools.trace.tick_lead()](../tools/fcn_tools/trace.py)): the counts the trace saw
  (`counts_seen`), those first seen before their tick was due (`seen_before_due`: the count was
  ahead of the clock), those seen more than a period and 100 µs before (two or more ahead,
  `seen_more_than_a_tick_before_due`), the most a count was seen early (`most_before_due_us`),
  and the longest stretch with the count ahead (`longest_stretch_ahead`, in ms): consecutive
  counts each first seen before their tick was due, from the first sight of the first to the
  time the last one's tick was due. The trace sees the count only at these events, so a stretch
  begins at a sight, which can be after the count got ahead, and a count it never saw (followed
  by the next before any event) is taken to be like the counts around it. Nor is a stretch a
  time with the count ahead throughout: it goes on as long as each new count is first seen
  before its tick was due, also where the count stood on the grid for a moment in between (with
  the old give-back of bug 011, at every boundary until the tick raised there was taken).

  With the fix of bug 011 a correct node cannot keep the count ahead for long. The tick thread
  raises no tick at a boundary while the kernel already holds it, and makes none up unless the
  count is behind, so a count ahead rises only by ticks that were already pending, at most one
  on each task's thread (a second SIGALRM to a thread that holds one merges with it): with the
  node's 8 tasks it is back on the grid within 8 periods. In the verification of that fix
  (`--seconds 24 --downloads 1 --control-seconds 12` rehearsals on the laptop on battery, the
  bench's traces read with this rule), the longest stretch per condition was 0.7 to 1.9 ms with
  the fix (27 conditions of 5 runs) and 250 ms to 1.8 s with the old give-back (24 conditions of
  4 runs); counts seen more than a period early came 9 times in 7 of the 27 conditions with the
  fix. The bench refuses a run with a stretch longer than 50 periods (`LEAD_LIMIT_PERIODS`, in
  `config` as `lead_limit_periods`), which a node that keeps its made-up ticks gives (each of the
  24 conditions of the old give-back above). Before this rule the bench refused every release
  more than a tick and 100 µs early instead: in those rehearsals 1 of the 4 runs of the old
  give-back and 2 of the 5 runs of the fix, each for one sensor job 1.5 to 1.7 ms early with the
  count two ahead. The two conditions of the fix that were refused so (both flood runs) have
  longest stretches of 1.6 and 1.9 ms; their jobs are now counted.

  The rule also refuses a trace whose grid falls due most of a period or more later than the
  kernel's ticks (a TICK_BASE event with too late a time), but not every trace whose grid is
  wrong. A base less late keeps ahead only the counts seen soon enough after their tick: moved
  later in those two flood traces and in the download run of a `--seconds 24 --downloads 1
  --control-seconds 12` rehearsal of this rule (on AC power), by 0.8 ms or more it was refused
  in all three, by 0.2 or 0.5 ms only in the download run. Nor does the rule refuse a trace that
  missed a base: a drop gives up at least 6 ticks and moves the base later, so the counts after
  a missed base look late, not ahead. Left out one at a time, the two later bases of that
  download run (34 ticks dropped) made the sensor's releases after them about 15 and 19 ms late,
  which the bench reports as lateness and does not question.
- *The processing task.* Its jobs are those the sensor task released (its sample's queue send),
  measured from that sensor job's arrival, which is how the schedulability check counts its
  response. A stretch released by the health task (the pack mutex given back) continues the job
  before it; one released by its 30 ms receive timeout is counted (`not_released_by_a_sample`)
  and left out.
- *Latency.* For each frame of BMS_PackStatus, BMS_CellVoltages1/2 and BMS_Temperatures:
  - sample → transmit done: from the release of the sensor job that took the frame's sample to
    the model's end of frame, when a real receiver would have the frame;
  - sample → observer: from the same release to the observer's kernel receive time, which
    includes the transport's delivery and excludes the observer's wake-up;
  - both also from the job's arrival (adding the tick's own lateness), and the delivery from end
    of frame to the observer on its own.

  The frame's sample is found by its E2E Profile 11 counter. The k-th publish of a message
  carries counter k mod 15 and the k-th sample (every second sample for the cells, every tenth
  for the temperatures). The counters are unwrapped along the bus, the gaps are held against the
  node's count of superseded frames, and each sample is identified by its read in the trace; a
  second sample read in the same sensor job (an overrun pass) has no release and is counted and
  left out. The bench refuses a run with a sample lost at the full queue, a suppressed or failed
  publish, more frames of a message in the trace than the queue sent (beyond the three a stop can
  leave), more gaps than supersessions, a frame that ends before its sample was read, a latency
  above 1 s, a median latency of a sensor period (10 ms) or more, or an observer that did not see
  exactly the node's frames in the node's order and with their content. A frame ending before its
  sample shows a match that is late by a sample; a match early by a sample breaks no such rule
  and makes every latency a period too long, which the median shows (a node whose frames reach
  the bus a period late more often than not would have missed every deadline of its table, and
  a single frame held up by the host does not move the median). The verification of phase 6
  planted both in a scratch copy (every frame matched to the sample after, and to the sample
  before, its own) and saw both refused; before the median check, the early one had passed with
  every latency 10 ms too long.
- *Periods.* For every cyclic identifier of the node: the intervals between consecutive arrivals
  at the observer, minus the DBC's cycle time; an interval with an untrusted end is left out and
  counted.
- *CPU.* FreeRTOS's run-time statistics (`run_time_us` per task over `run_time_total_us`), pooled
  over the runs of a condition, the idle task's share among them; the run time per job (run time
  over the jobs the trace counted over the whole runs), next to the task table's design budget,
  which is per job, or for can_rx, can_tx and diag per window of the table's period. From the
  trace, within the analysis window: each task's share (pooled over the runs' windows), each
  job's execution time, and each task's demand in consecutive windows of its table period on
  CLOCK_MONOTONIC.
- *Stack.* `stack_peak_bytes − stack_start_bytes` (what the task's code used of its host thread's
  stack) against `stack_size_bytes` (the stack it was created with, meant for the target), and
  the margin; the maximum over every run of every condition.

**The conditions.**

- *Idle:* the node alone with the observer, `--seconds` (120 s).
- *Flood:* the same with frames of 0x700 (below every frame of the node in priority, 8 bytes of
  0x55) offered at half of the 500 kbit/s bus by `fcn_tools.bench.Flood`, 120 s.
- *Download:* `--downloads` (3) runs, each started through fcn_boot from a flash holding the
  factory image. In each, the flasher (`--no-reset`) downloads the release node, stripped (an
  image of 252,560 bytes in the final run), into the other slot; the figures cover the download
  from the tester's first request frame to the node's last response frame at the observer.
  `--no-reset`, because a run that ends in a reset writes no statistics.
- *Control:* the idle run again without the trace, `--control-seconds` (60 s).

Idle, flood and control figures are taken from 1 s after the node's first heartbeat at the
observer to its last heartbeat, and the download's from the tester's first request frame to the
node's last response frame; only frames whose times are trusted mark these edges. (The
verification of phase 6 found the edges taken from every frame: in one of its quick runs a
heartbeat read across a step of 1.49 s had a time 0.92 s before the first heartbeat's read,
which put the start of the window into the node's start-up, 392 sensor jobs where 3 s hold
300.) Every run is at 500 kbit/s with sensor seed 1.

**Counts, and why they are enough.**

- 120 s give about 11,900 sensor jobs and BMS_PackStatus frames per condition and transport,
  enough for p99.9 (5000 needed); the cell messages, about 5,950 frames, have it too.
- Health jobs and temperature frames, about 1,190, have p99 and no p99.9.
- The three downloads give about 7,000 sensor jobs (6,996 and 6,998 in the final run) and about
  700 health jobs (699 and 700; p99 only).

**What it says about a microcontroller.** The orderings carry over: which frame carries which
sample. The times do not, and neither do the counts of a run: its jobs and frames, the
publishes missing on the bus, the ticks dropped and the jobs released early are what the host
let the node do in the run's duration (a host that makes the node give up ticks leaves its
10 ms jobs short of 100 a second).

- Every time here is that of a Linux thread under the host's scheduler. A job "runs" in
  FreeRTOS's view while the host may have taken its thread away, and the tick and the simulated
  interrupts are signals.
- The execution times and CPU shares are x86-64 times and say nothing about a Cortex-M3; the
  task table's budgets stay design figures (see [the limits](#what-the-figures-do-not-say)).
- The stack depths are those of host threads with x86-64 frames. They include the signal frames
  of the port's tick and interrupt signals, which land on whichever task runs and hold the
  thread's whole register and floating-point state. A Cortex-M3 takes far less from a task's
  stack: on exception entry the hardware stacks an 8-word frame (32 bytes, no FPU, and one word
  of padding when it realigns the stack to 8 bytes) onto the stack in use, under FreeRTOS the
  task's process stack (PSP); the handler then runs on the main stack (MSP), and so does any
  exception nested in it; a context switch saves r4 to r11, 8 words more, on the task's stack. A
  host peak above a task's configured size is therefore no overflow of the target. The target's
  own high-water marks are measured on the Cortex-M3 build in QEMU, in
  [target](#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu) below.

**Results.** The final run is [results/node_timing.json](../results/node_timing.json), drawn in
[results/node_timing.png](../results/node_timing.png). Every time below is host timing of the
POSIX port, and so are the counts of a run (the result's `host_timing_note`): its jobs and
frames, the ticks dropped and the jobs released early are what the host let the node do in the
run's window. Each idle and flood run had 11,899 sensor jobs and 1,189 health jobs, and the three
downloads 6,996 and 6,998 sensor jobs and 699 and 700 health jobs (SocketCAN and UDP;
`summary.<transport>.<condition>.sensor_jobs`, `release.health.jobs`). The summary's
distributions (`summary.<transport>.<condition>`), in µs, p50 / p99.9 / max unless the row says
otherwise:

| µs | SocketCAN idle | SocketCAN flood | SocketCAN download | UDP idle | UDP flood | UDP download |
|---|---|---|---|---|---|---|
| sensor release lateness | 48 / 404 / 790 | 36 / 767 / 997 | 44 / 500 / 1618 | 49 / 301 / 737 | 40 / 804 / 4161 | 47 / 415 / 2190 |
| sensor start lateness | 54 / 407 / 979 | 40 / 770 / 997 | 47 / 500 / 1618 | 56 / 341 / 738 | 45 / 812 / 4188 | 51 / 439 / 2227 |
| sensor start after release | 0.5 / 121 / 206 | 0.2 / 144 / 319 | 0.4 / 98 / 362 | 0.6 / 140 / 583 | 0.3 / 131 / 299 | 0.4 / 102 / 181 |
| health start lateness, p50 / p99 / max | 45 / 116 / 243 | 65 / 344 / 706 | 57 / 230 / 388 | 50 / 284 / 428 | 36 / 194 / 355 | 56 / 189 / 328 |
| processing response from the sensor job's arrival | 131 / 618 / 1114 | 94 / 886 / 1065 | 110 / 625 / 1685 | 133 / 566 / 988 | 104 / 888 / 4257 | 115 / 610 / 2308 |
| BMS_PackStatus, sample → transmit done | 367 / 744 / 1352 | 334 / 796 / 983 | 366 / 783 / 7533 | 369 / 799 / 1210 | 346 / 851 / 2542 | 366 / 799 / 1066 |
| BMS_PackStatus, sample → observer | 397 / 839 / 1395 | 356 / 841 / 1026 | 395 / 886 / 10132 | 405 / 912 / 1304 | 375 / 895 / 2715 | 401 / 851 / 1094 |
| BMS_Heartbeat period deviation, p50 / p99.9 / min / max | −0.9 / 548 / −1004 / 991 | −2.5 / 796 / −1035 / 1009 | −1.4 / 682 / −6400 / 9743 | −1.1 / 624 / −885 / 908 | −0.5 / 825 / −2820 / 4248 | −1.8 / 724 / −2213 / 2099 |

The medians stay within 36 to 49 µs (sensor release lateness) and 334 to 369 µs (BMS_PackStatus
to the bus) in all six. The worst cases are a few jobs and frames under the flood and the
download: the sensor task's release lateness reached 4.16 ms (UDP flood), 2.19 ms (UDP download)
and 1.62 ms (SocketCAN download), against at most 0.997 ms in the SocketCAN flood and 0.790 ms
on the idle bus; the processing task's response 4.26 ms (UDP flood); and BMS_PackStatus reached
the bus at most 7.53 ms and the observer at most 10.1 ms after its sample in the SocketCAN
downloads, at most 2.54 and 2.72 ms in every other condition. None of these is a job on a base
moved by a dropped tick: no run dropped one (below). The other protected messages, sample →
transmit done (`transports.<transport>.<condition>.latency`): p50 803 to 841 µs and at most
10.6 ms (BMS_CellVoltages1), p50 1.03 to 1.07 ms and at most 11.2 ms (BMS_CellVoltages2), both
maxima in the SocketCAN downloads, and p50 1.28 to 1.31 ms and at most 4.19 ms
(BMS_Temperatures, UDP flood).

No job was released more than a tick early (`released_more_than_a_tick_early` 0 for both tasks
in every condition), and none on the idle bus before its tick was due. Under the flood and
during the downloads the sensor task had jobs released before their due time: 1 in the SocketCAN
flood run, 3 in the SocketCAN downloads, 2 in the UDP flood run and 3 in the UDP downloads, the
earliest of them 824, 915, 831 and 906 µs early; and the health task one, 746 µs early, in the
UDP downloads (`release.<task>.released_before_due` and the minima of `release_lateness`). The
processing jobs those samples released give the negative minima of the processing response,
−769, −836, −736 and −858 µs. The trace saw the tick count ahead of the grid 4 to 32 times per
condition, never more than a period ahead (`tick_lead.seen_more_than_a_tick_before_due` 0), and
the longest stretch ahead was 0.861 to 0.933 ms per condition (`tick_lead.longest_stretch_ahead`),
against the limit of 50 periods.

posix_tick.c made up 6 to 59 ticks per condition and gave 4 to 32 of them back
(`runs[].tick_catch_ups`, `tick_give_backs`). The host made the node give up no tick in any run,
the control runs included (`runs[].tick_dropped` 0). A drop would show in the periods and in
`release.<task>.after_drop`, the first job of each task after it with its lateness on the moved
base and on the base before; that list is empty in every condition, and
`sensor_first_jobs_after_a_drop` and `health_first_jobs_after_a_drop` are 0: every lateness here
is on the base the run started with. The sensor task's longest period was 4.14 ms over its 10 ms
in the UDP flood run and at most 2.14 ms over in the other conditions
(`release.sensor.period_deviation`). BMS_Heartbeat had one interval of a cycle and a half or
longer, in the SocketCAN downloads (9.74 ms over its cycle, the table's maximum), and so had
BMS_PackStatus and the two cell messages, once each
(`periods.<message>.a_cycle_and_a_half_or_longer`); no other interval of a cyclic message was
that long. The heartbeat is the sensor task's first act in each period, and the sensor task's
longest period in those downloads was 1.57 ms over its 10 ms, so that delay arose between the
sensor task and the observer, the stretch that the latency maxima of those downloads above
measure.

Every run passed the refusal rules above: no sample lost, no publish missing on the bus
(`publishes_missing_on_the_bus` 0), no overrun, no trace record dropped, and every observer saw
exactly the node's frames. The wall clock did not step in any run (`runs[].wall_clock_steps` 0),
and no frame of the protected messages and no interval of the cyclic ones had an untrusted time
(`frames_time_not_trusted`, `intervals_time_not_trusted` 0).

One trace record cost 20.7 to 23.2 ns (`runs[].trace_event_cost_ns`) at 2,415 to 10,810 events a
second, under 0.1 % of the time in every run (`trace_time_share`, a lower bound). The control
runs without the trace are no better beyond 0.1 % of the run time: an idle share of 97.0 %
(SocketCAN) and 96.9 % (UDP) against 97.1 % and 96.9 % with the trace, and a BMS_Heartbeat
period deviation p99 of 324 µs and 321 µs against 299 µs and 321 µs with it
(`transports.<transport>.control`).

The idle task had 97.1 % (SocketCAN) and 96.9 % (UDP) of the run time on the idle bus, 93.0 % and
91.5 % under the flood, where can_rx took 4.6 % and 5.8 %, and 89.6 % and 89.4 % during the
downloads, where diag took 3.2 % and 3.3 % and can_rx 3.3 % and 3.5 % (`cpu.idle_share`,
`cpu.tasks.<task>.share`). The run time per job, x86-64 host time, next to the task table's
design budget (`cpu.tasks.<task>.run_time_per_job_us`): sensor 27 to 41 µs (100 µs), processing
28 to 37 µs (160 µs), health 654 to 759 µs (5,466 µs). Single jobs ran up to 5.10 ms (health, UDP
idle, `execution_per_job.max`) in FreeRTOS's view, which includes any time the host took the
thread away.

The host stack depth, the maximum over every run (`stack_max`, `own_bytes` against
`size_bytes`): health 4,712 bytes against the 4,096 it was created with (in both flood runs;
4,648 in the SocketCAN downloads and the UDP idle run, 2,824 in the other two conditions), IDLE
2,072 against 2,048 in every condition, flash 3,368 of 4,096, and the other tasks 2,248 to 2,536
of 4,096. These are host threads with x86-64 frames and the port's signal frames (above), not an
overflow of the target. The target's, measured on the Cortex-M3 build in QEMU
([results/target.json](../results/target.json), `stacks`: the deepest point seen in 30 records
of 25 runs, 5 of each of five workloads with W4's measured twice, not a bound), are all inside
their stacks: flash 1,364 of 2,048 bytes, in W4's update over the bus, a margin of 620 bytes
after the 64-byte reserve, then health 1,012 of 2,044, can_tx 740 (in W5's bus-off), diag 556,
process 516, sensor 292, can_rx 260, and IDLE 196 of 1,020. No task is marked as not exercised:
the deep paths of can_rx, diag and flash ran in W4, can_tx's bus-off in W5
([target](#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu) below).

**Command.** `python bench/node_timing.py`; `--transport`, `--seconds`, `--downloads`,
`--control-seconds`, `--flood-load` and `--sensor-seed` change the plan, and each is recorded in
`config`.

## bus_load: the load on the bus

**What it measures.** Every frame on the bus over at least 60 s of an idle bus (the node alone
with the observer) and over one download, on SocketCAN and on the UDP bus. For each identifier:
frames per second, the exact length of every frame in bits with its stuff bits, bits per second,
and its share of the 500 kbit/s bus. Also the total load; the node's frames, the tester's
requests (0x7E0) and the node's diagnostic responses (0x7E8) apart; and the DBC's nominal load
next to what was measured.

**How.** The [same observer](#the-clocks-of-a-run) captures every frame. Each frame's length
comes from [fcn_tools.canbits](../tools/fcn_tools/canbits.py), the independent reference of
lib/can/can_bits (held against it on more than 100,000 frames), applied to the frame's
identifier, format, DLC and data.

- The load counts the 3 bits of intermission after every frame, so that a full bus is 100 %;
  the figures without it are given as well.
- Frames per second are the frames in the window over its length, exact to one frame at each
  edge. The window of the idle run starts 1 s after the node's first heartbeat and ends at its
  last; that of a download runs from the tester's first request frame to the node's last
  response frame. Only frames whose times are trusted mark the edges (one time across a step of
  the wall clock can be a second off, and the window's length with it, see node_timing); a frame
  whose time is not trusted is placed in or out of the window by the time of its read.
- The DBC's nominal load of each cyclic message is its length plus the intermission, times 1000
  over its cycle time in ms, with two lengths: the worst-case stuffed length any content can
  need, and a typical length, the mean of 2,000 frames of its identifier and DLC with random data
  from a fixed seed.

**Checks against the node's own counters.** The frames of the node that the observer captured
must equal the frames its controller model sent (`tx_frames`), or no result is written. The
model's busy time over the run (its own frames and those it received on its timeline) is given
next to the captured frames' share over the same span.

**UDP against SocketCAN.** The frames, their lengths and the loads are the same on both: the
content does not depend on the transport, and the node's frames are paced by its controller
model in both cases. What differs is how a frame reaches the observer: the vcan loopback, or one
of fifteen UDP datagrams. Neither transport is a wire: the tester's frames reach the observer
when they are sent, not when a bus would carry them, so their load is what was offered; the
node's model places them on its own timeline.

**What it says about a microcontroller.** The lengths, the nominal load and each message's share
are protocol data and hold for the same frames on a real bus. The frames per second depend on the
host keeping the node's time: a host that makes the node give up ticks leaves its 10 ms messages
short of 100 per second, and the result records the ticks given up.

**Results.** The final run is [results/bus_load.json](../results/bus_load.json), drawn in
[results/bus_load.png](../results/bus_load.png). The frames' lengths and the nominal load are
protocol data; the frames per second, and the loads with them, depend on when the host ran the
node's tasks (the result's `host_timing_note`).

- *Idle* (a window of 58.99 s): the node sent 327.0 frames a second, a load of 7.7 % of the
  500 kbit/s bus on both transports, 7.6 % without the intermission
  (`summary.<transport>.idle_load`, `idle_load_without_intermission`), against the DBC's nominal
  7.6 % with the typical lengths and 8.8 % with the worst case (`idle_nominal_load_typical`,
  `idle_nominal_load_worst_case`; protocol data). Each message came at its nominal rate to
  within the frame at each edge of the window (100.0 a second for BMS_PackStatus and
  BMS_Heartbeat, 50.0 for each cell message, 58 BMS_NodeInfo frames in the window), with mean
  lengths of 112.1 to 121.0 bits against typical lengths of 110.7 to 112.8 bits and a worst case
  of 132. That puts each message's load at 0.99 to 1.08 times its typical nominal load
  (`transports.<transport>.idle.nominal.<message>.load_ratio_to_typical`), and the total at 1.02
  times (derived: `idle_load` over `idle_nominal_load_typical`).
- *Download* (one per transport, windows of 23.31 s and 23.29 s): 47.7 % of the bus on both
  transports (`download_load`), of which the tester's requests (0x7E0) 37.2 % at 1,556 and
  1,557 frames a second (`download_tester_load`; what was offered, as above) and the node's
  frames 10.5 % (`download_node_load`), its diagnostic responses (0x7E8) 2.7 % of the bus among
  them (`download_node_diag_load`).
- *Checks.* The observer captured every frame the node's controller model sent, 19,620 of 19,620
  idle and 10,608 of 10,608 in the download on both transports (`node_counters.tx_frames`,
  `captured_node_frames`), and the 36,268 tester frames it captured are the 36,268 the node
  received. The model was busy 7.6 % of the idle run and 45.2 % of the download run
  (`idle_model_busy_share`, `node_counters.model_busy_share`), the captured frames' share
  without intermission over the same spans 7.6 % and 45.2 %
  (`node_counters.captured_share_without_intermission`). The host made the node give up 6 ticks
  in the SocketCAN download, less than one period of its 10 ms messages, and none in the other
  runs (`node_counters.tick_dropped`). The wall clock did not step in any run, and no frame had
  an untrusted time (`times_not_trusted` 0).

**Command.** `python bench/bus_load.py` (`--seconds` of at least 60, `--downloads`,
`--transport`).

## bus_off: the way into bus off and the recovery

**What it measures.** How the simulated CAN controller goes bus off under a fault, and how the
node gets back onto the bus once the fault is gone, at 500, 125 and 1000 kbit/s, for the two
faults that take the controller bus off in the model:

- `short`: CAN_H shorted to CAN_L (`can.fault short`). The bench polls `can.status` every 1 ms and
  removes the short (`can.fault none`) as soon as it sees the bus-off count rise.
- `tx_errors`: `can.inject tx 32`, 32 transmission attempts destroyed by bit errors; the
  disturbance ends by itself with the last of them, at the bus off.

A bus held dominant and a bus nobody acknowledges never take the node bus off (it ends error
passive; tests/system/test_can_faults.py), so the bench has no trials of them.

For each trial: the transmit error counter attempt by attempt; the times from the fault to error
passive and to bus off; the hold-off of the node's recovery policy; the recovery sequence (ISO
11898-1's 128 occurrences of 11 recessive bits) in bit times and in ms, next to the standard's
1408 bit times; the time from the removal of the fault to error active, and to the end of the
first frame the node transmitted after it; the BMS_Heartbeat values the node never sent; and the
DTCs CAN_BUS_OFF and CAN_ERROR_PASSIVE as BMS_Fault reported them. At the end of each bit rate a
short is held through 7 bus offs, which shows the hold-off doubling from 100 ms to its 1600 ms
limit.

**Conditions.** One node per bit rate, on the UDP transport by default (`--transport socketcan`
for vcan0), on an idle bus. The trials alternate between the faults after a seeded random wait
of 0 to 20 ms, so that faults fall at every phase of the node's 10 ms schedule. Each trial starts
with the node error active, both counters 0, at least 5.2 s after its last recovery (the policy's
stable time of 5 s, after which the hold-off is 100 ms again), and both bus-off DTCs healed in
the last BMS_Fault it sent.

**Where each time comes from.** Every time is CLOCK_MONOTONIC unless said otherwise.

1. *The controller's trace* (`can.trace`, host only:
   [platform/posix/posix_can_trace.h](../platform/posix/posix_can_trace.h)), recorded by the
   node's hardware thread, which runs the controller model. For every step into bus off and out
   of it, it keeps the model's time of the step and the start of the thread's pass that carried
   it out, the state, the error counters, the model's count of destroyed attempts and the number
   of frames the node has transmitted; for the first frame after a recovery its start of frame,
   when it entered its mailbox, and its end of frame. The model's times follow exactly from its
   rules and the times they start from, and a start is sometimes a host time (below, error
   passive to bus off); the pass times are the host's. Adding a record copies 64 bytes into a ring
   of 256 with no clock read, no system call and no lock; on a healthy bus nothing is recorded
   ([docs/can-simulation.md](can-simulation.md) gives its measured cost).
2. *The node's log*, stamped with the node's clock when each line is made, to the microsecond:
   the transmit task's "controller state 1 -> 2" (just after it took the bus-off event, which
   starts the hold-off timer), "bus off: requesting recovery" (just before it asks for the
   recovery) and "controller state 2 -> 0"; the health task's DTC lines.
3. *`can.status`* before and after each trial: the model's counts of destroyed attempts, bus offs
   and late re-synchronisations.
4. *An observer* in the bench's process, a socket on the same bus read by a thread of its own.
   Each frame gets the monotonic time at which `recv()` returned (the kernel's arrival plus the
   thread's wake-up) and the kernel's receive time (CLOCK_REALTIME). A kernel time is used only
   for the interval between two frames, and only where the monotonic times of the same frames
   agree within 1 ms, which leaves out an interval across a step of the wall clock. The first
   frame after each recovery is found by its number among the node's frames, which the trace
   gives, not by comparing clocks; that holds because the observer hears every frame from the
   node's start, which the run's counts check.
5. *The node's statistics* after an orderly stop.

**The intervals, and who fixes each.** The result labels every figure with its part: "model"
(the controller model by ISO 11898-1's rules alone: the same on any host and whatever frames the
node sends), "policy" (the node's recovery policy, on the FreeRTOS tick), "host" (when the host
ran a thread), "mixed" (a sum of them, among them the node's schedule: which frames it sends
when).

| Interval | From → to | Part |
|---|---|---|
| fault to bus off | the pass that applied the fault → bus off (model) | mixed: the wait for a frame to send, then 24 (short) or 32 (tx_errors) destroyed attempts |
| error passive to bus off | model times | mixed: 16 destroyed attempts of an error-passive transmitter (model): under a short 26 bit times apart whatever the frames, 416 bit times; under tx_errors each half the frame attempted (rounded down) plus 25 bit times, so the frames in the node's mailboxes (its schedule) set the length; and a start at a host time (below). Under a short the trials that no host time entered are "model" (`passive_to_bus_off_bits`) and the others "mixed" (`passive_to_bus_off_bits_not_exact`, their count and values); under tx_errors the figure is "mixed" (`passive_to_bus_off_bits`), with the trials that no host time entered apart (`passive_to_bus_off_bits_exact`) |
| bus off to driver | bus off (model) → the transmit task's log line | host |
| hold-off | the transmit task's two log lines | policy: 100 ms of app/can_io.c in whole ticks, plus the host's wake-up of the task |
| request to count | the request's log line → the pass that served it | host |
| recovery sequence | that pass → error active (model) | model: 128 × 11 bit times exactly, 2.816 ms at 500 kbit/s, 11.264 ms at 125 kbit/s, 1.408 ms at 1 Mbit/s; a trial that differs by a nanosecond is refused |
| report lags | model time → the pass that carried it out | host |
| active to first submit | error active (model) → the first frame's mailbox | host |
| first frame on the bus | mailbox → its end of frame | mixed: arbitration and the length (model) of whichever frame the node sent first (its schedule; its length is `first_frame_bits`), and a start a late pass moved (host) |
| removal to error active, removal to first frame | `can.fault none` (short) or the bus off (tx_errors) → model times | mixed |
| removal to frame heard | removal → the observer's thread | mixed, including the observer's wake-up |
| bus silence heard | the last frame before → the first after, by kernel times | mixed |
| DTC heal | error active (model) → the health task's log line that the DTC is no longer active | mixed |

The recovery sequence equals the standard's minimum by construction of the model on an idle bus,
where no frame shortens or lengthens the recessive runs: the figure shows that the model
implements rule 12 and that the host never stretches it, not how a real controller behaves. The
DTC heal counts 50 health cycles of 100 ms from the cycle that saw the bus off, which lies within
the hold-off, so a heal can come a little before 5 s after error active. The bench's own polling
of `can.status` (every 1 ms until the bus off, every 5 ms until error active) is served in passes
of the hardware thread, so the host figures include passes the bench caused; the model's figures
are untouched by them. The hold-off is measured between two log stamps of the transmit task; the
policy's timer starts a few microseconds before the first of them.

Error passive to bus off is a chain of the model's times, but two kinds of start in it are host
times ([lib/can/can_ctrl.c](../lib/can/can_ctrl.c)). A pass of the hardware thread more than a
frame length late starts the frame that was due at its own time, which `late_resyncs` counts,
over the whole trial: the count does not say where. A frame loaded into an idle bus starts when
it entered its mailbox, at the driver's time; between two destroyed attempts the mailboxes are
empty only after the transmit queue recalled them (a frame gone stale in a mailbox,
[lib/can/can_txq.h](../lib/can/can_txq.h)), and nothing counts such a start. The trace does not
record when each attempt started, nor which frame it was. So a trial counts as one that no host
time entered (`runs[].trials.<fault>.passive_to_bus_off_exact`) when `late_resyncs` is 0 over
the trial and the interval is a whole number of bit times to the nanosecond (a bit is 8000, 2000
or 1000 ns at the three bit rates). A frame loaded at a host time that falls on the bit grid by
chance passes both tests (at 1 Mbit/s about one such start in 1000 would): under a short it then
shows as more than 416 bit times and the trial is refused, under tx_errors it counts as exact.

**What makes a run fail, and what is repeated.** No result is written when a trial has more or
less than one bus off; a transmit error counter off ISO 11898-1's rules at any sample; error
passive other than at 128 or bus off other than at 256, after other than 24 or 32 destroyed
attempts; under a short, error passive to bus off other than 416 bit times in a trial that no
host time entered; a recovery other than 1408 bit times exactly, or with counters other than 0;
the driver's log lines out of order with the trace; an observer that did not hear the frame the
trace names; or any fault active other than the two of the bus. Per bit rate, no result unless the
controller's bus-off events, the queue's bus-off count and its recovery requests equal the bus
offs the bench caused; the hold-off is back to 100 ms at the end; no event frame was dropped or
expired; the queue's accounting holds; both DTCs end with status 0x2E and one "active" and one
"no longer active" line per episode; the frames heard equal the frames sent; the BMS_Heartbeat
values missing equal those the queue superseded; and the persisting short shows 24 attempts and
1408 bit times at every bus off and N − 1 recoveries under the short. The verification of phase 6
built a scratch copy whose controller model recovers after 127 occurrences instead of 128, and
the bench refused its first trial (a recovery of 2.794 ms, not 1408 bit times) with nothing
written.

The host can make a trial unusable, and the bench repeats it: a short removed only after the node
had already asked to recover (the bench was held up for most of the 100 ms), or a hold-off above
141 ms (it looks doubled because the host held the transmit task up). Repeats are listed
(`repeated_trials`) and limited to 10 % of the trials + 5 per bit rate. Whether the first
heartbeat after a recovery was fresh, and whether the first BMS_Fault after it already carried
the DTC bits, depend on when the host ran the node's tasks: they are counts in the result, never
failures.

**Trial counts.** 100 trials of each fault at each bit rate, 600 in all, plus three persisting
shorts. The model's figures (the recovery sequence, the destroyed attempts to bus off, the TEC
at error passive and at bus off, and error passive to bus off under a short in the trials that
no host time entered) are constants, and no result is written when one differs in a trial: one
trial shows the value, and the others show that it does not vary (the minimum equals the
maximum). The figures that depend on the frames the node sends, error passive to bus off under
tx_errors and the first frame on the bus, vary from trial to trial and are "mixed". For the host
and mixed figures, n = 100 per fault and bit rate gives p50 and p90; p99 would need 500 trials
(about 4.5 hours). Every trial's values are kept in the JSON (`runs[].trials`). Almost all of a
trial's time is the stable time the policy needs before the next trial can start with the
initial hold-off.

**What it says about a microcontroller.** The way into bus off (24 or 32 attempts, TEC 128 and
256) and the 1408 bit times of the recovery are ISO 11898-1's; a controller that follows the
standard behaves the same on an idle bus. On a real bus, traffic during the recovery would change
the count (a frame passing contributes one occurrence); this bench measures an idle bus only.
The hold-off and its doubling are the node's policy and would be the same on a microcontroller,
timed by its tick. The host parts are wake-ups of Linux threads and say nothing about a
microcontroller, where the driver sees the bus-off interrupt within microseconds. The heartbeat
values lost follow from the time off the bus (mostly the 100 ms hold-off) and the 10 ms period.

**Results.** The final run is [results/bus_off.json](../results/bus_off.json), drawn in
[results/bus_off.png](../results/bus_off.png), on the UDP transport; each figure carries its part
in the result. No trial was repeated (`summary.<bit rate>.repeated_trials` 0), and every check of
every bit rate held (38 each, `runs[].checks`), among them the 207 bus offs caused per bit rate
against the controller's events, the queue's bus-off count and its recovery requests, and the
frames heard against the frames sent.

- *Standard and model.* The recovery sequence was 1408 bit times in every trial, 200 per bit
  rate with the minimum equal to the maximum: 2.816 ms at 500 kbit/s, 11.264 ms at 125 kbit/s and
  1.408 ms at 1 Mbit/s, the standard's minimum (`recovery_sequence_ms`, "model";
  `standard_minimum_recovery_ms`, "standard"). Every trial went error passive at a TEC of 128
  and bus off at 256, after 24 destroyed attempts under a short and 32 under tx_errors
  (`destroyed_attempts_to_bus_off`; `runs[].trials.<fault>.tec_at_passive`, `tec_at_bus_off`).
  Error passive to bus off under a short took 416 bit times in every one of the 291 trials that
  no host time entered, 96 at 500 kbit/s, 100 at 125 kbit/s and 95 at 1 Mbit/s
  (`passive_to_bus_off_bits`, "model"; `runs[].trials.short.passive_to_bus_off_exact`).
- *Error passive to bus off, mixed.* The other 9 trials under a short
  (`passive_to_bus_off_bits_not_exact`, "mixed"), 4 at 500 kbit/s and 5 at 1 Mbit/s, each had a
  late pass of the hardware thread counted (`runs[].trials.short.late_resyncs` 1 or 2). Six of
  them still took 416 bit times (the count covers the whole trial and does not say where the
  late pass came), and three at 1 Mbit/s took 542, 569 and 571 bit times. Under tx_errors it took
  1280 to 1435 bit times at 500 kbit/s, 1286 to 1360 at 125 kbit/s and 1296 to 1657 at 1 Mbit/s
  (`passive_to_bus_off_bits`, "mixed": 16 attempts, each half the frame attempted, rounded down,
  plus 25 bit times, the frames being the node's schedule), and 1280 to 1360, 1286 to 1360 and
  1296 to 1360 bit times in the 98, 96 and 93 trials that no host time entered
  (`passive_to_bus_off_bits_exact`). At 125 kbit/s 48 of those 96 values are not a multiple of
  16 bit times (at 1 Mbit/s 1 of the 93), so the frame attempted changed within the 16 attempts
  (derived from `runs[].trials.tx_errors`). Of the 13 others, 2 at 500 kbit/s and 7 at 1 Mbit/s
  had a late pass counted (`late_resyncs` 1 or 2), and the 4 at 125 kbit/s, 1321 to 1339 bit
  times, lay off the bit grid with `late_resyncs` 0, which leaves the start of a frame loaded
  into an idle bus at the driver's time (above).
- *Policy.* The hold-off was 100 ms plus 0.292 to 0.819 ms at the median of each fault and bit
  rate, and at most 1.12 ms more (`holdoff_ms`, "policy": 100 ms in whole ticks plus the host's
  wake-up of the task, as in the table above; derived: less the policy's 100 ms).
  The persisting short doubled it from 100 ms to the 1600 ms limit and held it there at every
  bit rate (`runs[].persisting_short.holdoffs_as_policy`), each of its 21 hold-offs 0.005 to
  0.919 ms above the policy's value (`persisting_short_holdoffs_ms`; derived).
- *Host.* Bus off to the transmit task's log line p50 45 to 75 µs, at most 523 µs
  (`host_bus_off_to_driver_ms`); the request to the pass that served it p50 25 to 26 µs, at most
  152 µs (`host_request_to_count_ms`); error active to the first frame in a mailbox p50 105 to
  130 µs, at most 487 µs (`host_active_to_first_submit_ms`).
- *Mixed.* Fault to bus off p50 5.01 to 8.41 ms at 500 kbit/s and 1 Mbit/s, 7.40 ms (short) and
  22.6 ms (tx_errors) at 125 kbit/s, at most 28.6 ms (`fault_to_bus_off_ms`). Bus off to error
  active p50 104 ms at 500 kbit/s, 112 ms at 125 kbit/s and 102 ms at 1 Mbit/s under both faults
  (`bus_off_to_error_active_ms`); removal of the fault to the end of the first frame p50 103 and
  104 ms, 112 and 113 ms, 101 and 102 ms (short and tx_errors), at most 114 ms
  (`removal_to_first_frame_ms`). The first frame after a recovery took 116 to 120 bit times on
  the bus (`first_frame_bits`, "mixed": the length of whichever frame the node sent first). The
  silence heard on the bus p50 112 to 139 ms (`bus_silence_heard_ms`), 1 to 10 trials per fault
  and bit rate left out where the two clocks disagreed by more than 1 ms.
- *Counts and the DTC heal.* 9 or 10 BMS_Heartbeat values lost per trial at 500 kbit/s and
  1 Mbit/s, 11 under a short and 12 or 13 under tx_errors at 125 kbit/s (`heartbeat_values_lost`,
  "mixed"). The first heartbeat after every recovery was fresh, and the first BMS_Fault after it
  already carried the DTCs, in 100 of 100 trials of each fault and bit rate
  (`first_heartbeat_fresh`, `dtc_reported_after_recovery`). The DTC heal took 4.95 to 4.96 s at
  the median and 4.90 to 5.00 s in all, none of the 600 at 5 s or more (the longest 4,999.8 ms;
  `bus_off_dtc_heal_ms`, "mixed"; derived from `runs[].trials.<fault>.dtc_heal`).

**Command.** `python bench/bus_off.py`; `--bitrates`, `--faults`, `--trials`, `--persist`,
`--transport`, `--seed` and `--max-delay-ms` change the plan.

## isotp_throughput: the transfer rate of ISO-TP and UDS

**What it measures.** How fast the tester's data reach the node in TransferData requests, for
block sizes from 1 byte to the node's maximum of 1024 data bytes (maxNumberOfBlockLength 1026);
where each block's time goes; and how fast the node's longest response reaches the tester. The
node is the release build as it is; the tester is the flasher's, udsoncan 1.26.1 over can-isotp
2.0.7, configured by `fcn_tools.diag.connect()` (flow control BS 0, STmin 0, frames padded with
0xCC).

**How, tester to node.** For each block size N (default 1, 5, 6, 16, 64, 128, 256, 512, 768 and
1024 bytes), one run of fcn_node is started directly, without the bootloader, on a fresh flash
whose slot A holds a factory image (a data payload adopted as CONFIRMED), so that slot B can be
written. Once the node's first status frame is on the bus, the bench runs the flasher's
programming sequence into slot B in blocks of N bytes (`flasher.plan_blocks()`): the sessions,
eraseMemory, RequestDownload (whose answer must be maxNumberOfBlockLength 1026), an image of
max(64 N, 512) bytes (a 256-byte header and a payload of seeded random bytes) in TransferData
blocks, RequestTransferExit and the check routine. The image validates and is never started. The node is
then stopped in order and its statistics are read.

**The three clocks**, each used for what it can tell:

- *The tester's:* `time.monotonic()` in the bench's process around each `transfer_data()` call,
  as the flasher times a block, and at the start of each request. It includes udsoncan's and
  can-isotp's work in Python before the first frame and after the response.
- *The wire's:* a third participant on the bus (a python-can socket of its own on vcan0, or a
  port of its own on the UDP bus, read by a thread of the bench) records every frame with its
  kernel receive time, so that one clock stamps the frames of both sides. On SocketCAN a tester's
  frame is stamped when the tester's write reached vcan0, and a node's frame when the node's bus
  model wrote it (its modelled end of frame plus the host's pacing lag); on UDP when the datagram
  reached the listener. A tester's frame is not stamped when the node's model delivered it at 500
  kbit/s; that time is computed from bit counts instead. These stamps are CLOCK_REALTIME and are
  used only for differences within a block; a block is left out of the decomposition, and counted
  (`clock_disagreements`, by reason), when a stamp goes back within it, when its wire time from
  the first frame to the response exceeds the tester's own measurement by more than 0.5 ms, or
  when its wire period differs from the tester's by more than 5 ms. (A step of the wall clock of
  less than 5 ms inside a period would pass and distort that one block; the steps seen were about
  a second.)
- *The node's:* its statistics after the orderly stop, on CLOCK_MONOTONIC. The mean write job is
  `confirm.flash_task.jobs.write.total_ns / run` (`total_ns`, added in phase 6: the sum of the
  times the flash task measures around each job, `plat_time_ns()` before and after
  `flash_job_run()`, the waits for the flash included; one 64-bit addition per job inside a
  critical section the flash task already enters). Also the download's counters (bytes, blocks,
  `transfer_us` from RequestDownload to the RequestTransferExit response) and the diagnostic
  task's events and `budget_waits`.

**Each block, cut into turns.** From the wire, every TransferData request is cut into the turns
of the two sides, which add up exactly to its period (from its first frame to the first frame of
the tester's next request): the node's flow controls (from the tester's frame that completed a
block of consecutive frames, or the first frame, to the node's flow control); the tester's bursts
(from a flow control to the last consecutive frame it releases); the node's last turn (from the
request's last frame to the response: the frames still to take, the write job, the response);
and the tester's turnaround (from the response to its next request). A turn is the time between
two frames on the wire, not the time a side is busy: while the tester sends a burst, the node
already takes the frames that have arrived.

**Computed per block, not measured.** The frames (a first frame and ceil((N + 2 − 6) / 7)
consecutive frames, or one single frame for N ≤ 5); the node's flow controls (one after the first
frame, then one after every 16th consecutive frame but the last); the diagnostic task's events,
E = frames + flow controls; the event floor of the mean period, (E + 1) / 2 ticks of 1 ms (the
task takes at most 2 events a tick, and each block also brings the transmit-done report of its
response: for 1024 bytes 147 frames, 10 flow controls, 157 events and 79 ticks, the floor
[docs/diagnostics.md](diagnostics.md) names; a single block can take less, its events falling
into fewer ticks of its own); and the bus time of the block's frames, flow controls and response
from their exact bit counts at 500 kbit/s. The node's telemetry stays on, and its bus time within
each block is reported too.

**Showing what sets the floor.** For every block size the mean period less the mean write job is
compared with the event floor; a straight line is fitted to the sizes of 6 bytes and more
(period − write job = intercept + slope × events), whose slope is compared with 0.5 ms per event,
the budget of 2 events per 1 ms tick; and the node's `budget_waits` per block count the ticks the
task waited with events left.

**The projection for blocks of 2048 bytes, which is not a measurement.** The node is not rebuilt
with another maxNumberOfBlockLength (phase 6, decision 2: the node as it is), so 2048-byte blocks
are never measured. The bench computes from the measured parts the line at the events of a
2048-byte block (293 frames and 19 flow controls, 312 events) plus a write job of 8 pages at the
measured write time per page of the 1024-byte blocks, and the saving for a 256 KiB image (128
blocks against 256) from the line itself. Every projected figure says `"projection": true`. It
assumes that a 2048-byte block costs what the line says of its events, that the write time scales
with the pages, and that the tester and the host behave as for the measured sizes; it leaves out
what a receive buffer of 2050 bytes would cost the node in RAM.

**How, node to tester.** On one more run of the node (no flash), `--responses` (500) requests
`19 0A` (ReadDTCInformation reportSupportedDTC, the node's longest response: 71 bytes with its 17
DTCs, a first frame and 10 consecutive frames) through `fcn_tools.tester.Uds`, each timed by the
tester. Each response is cut on the wire into the request to the node's first frame, the first
frame to the tester's flow control, the flow control to the node's last consecutive frame, and
the gaps between consecutive frames (the node hands out a consecutive frame only after the
transmit-done report of the one before, an event of the diagnostic task). Responses whose stamps
go back, or whose wire time exceeds the tester's own by more than 0.5 ms, are counted and left
out.

**Conditions and counts.** Both transports, one bench at a time on an idle machine, the node's
telemetry on the bus and nothing else (a flood during a download is in node_timing and bus_load,
and in test_download's timing test). 64 blocks per size (512 for 1 byte, 103 for 5, 86 for 6, as
an image has at least 512 bytes) give the medians and 90th percentiles of the periods, not the
99th; 500 responses per transport give the 99th percentile of the response time.

**What it says about a microcontroller.** The counts, the floor and the line's slope are the
node's own design: the same tick and the same budget of 2 events per tick set the same floor on a
Cortex-M3, where the diagnostic task's work per event is short against a tick. The bus times are
those of a real 500 kbit/s bus for these frames. What belongs to the host: the latency of its
scheduler at each tick boundary; the write job's waits (each 0.4 ms page program ends at the next
tick, because the platform's wait hook polls once per tick, so a 1024-byte write job takes about
4 ms on the host against 1.6 ms of programming); and the tester in Python, whose turnaround and
bursts a tester on a CAN adapter would not have. The node's processor time per event is not
measured here.

**Results.** The final run is [results/isotp_throughput.json](../results/isotp_throughput.json),
drawn in [results/isotp_throughput.png](../results/isotp_throughput.png). The periods, write jobs
and turnarounds are host timing; the event floors and bus times are computed, and the
projection is marked as one.

- *Blocks of 1024 bytes:* period p50 83.0 ms over SocketCAN and 83.0 ms over UDP
  (`summary.<transport>.block_period`), 12,322 and 12,339 bytes/s (`transfer_throughput`),
  against the event floor of 79.0 ms (157 events) and 36.8 ms of bus time (`block_event_floor`,
  `block_bus_time`); the write job 4.01 and 4.03 ms on average (`block_write_job_mean`), the
  tester's turnaround 0.580 and 0.533 ms (`block_turnaround_mean`).
- *The floor.* At every block size the mean period less the mean write job was within 0.427 ms
  of the event floor (derived from `transports.<transport>.transfer[]`: `wire.period_ms.mean`,
  `write_job_ms.mean`, `event_floor_ms`). The line fitted to the 8 sizes of 6 bytes and more has
  a slope of 0.500 ms per event (SocketCAN) and 0.501 ms per event (UDP) against the budget's
  0.5 ms, intercepts of 0.307 and 0.319 ms, and r² of 0.99996 on both (`projection_2048.fit`).
  The diagnostic task waited with events left 76.2 and 76.6 ticks per 1024-byte block
  (`budget_waits_per_block`). A block of 1 byte took p50 0.975 and 0.962 ms, against its floor
  of one tick.
- *Checks.* No block was left out of the decomposition (`clock_disagreements` 0 at every block
  size on both transports), and every full-size block was cut into its turns
  (`full_blocks_decomposed`). No stray frame and no response pending in any run.
- *The longest response* (71 bytes, 11 frames): wire time p50 6.40 ms (SocketCAN) and 6.42 ms
  (UDP), p99 7.80 and 8.02 ms, at most 8.79 and 8.47 ms (`longest_response_time`), 11,102 and
  11,065 bytes/s at the median (`longest_response_throughput`), against 3.14 ms of bus time; the
  gap between consecutive frames p50 0.425 and 0.428 ms; no response left out. The tester's own
  time for one response over SocketCAN was at most 21.2 ms (`response.tester_ms.max`), where the
  wire's longest was 8.79 ms: time in the tester's Python, not on the bus.
- *The projection* (`"projection": true`, not a measurement): blocks of 2048 bytes would carry
  12,452 bytes/s over SocketCAN and 12,447 over UDP, and save 0.167 s (0.8 %) and 0.169 s
  (0.8 %) of a 256 KiB image's transfer (`projected_2048_throughput`,
  `projected_256KiB_saving`, `projected_256KiB_saving_share`).

**Command.** `python bench/isotp_throughput.py`; `--transports`, `--block-sizes`, `--blocks` and
`--responses` change the plan.

## updates: end to end, and the 256 KiB image

**What it measures.** Updates of the running node over the bus with the flasher, 50 over
SocketCAN and 10 over the UDP bus, each from the image the one before confirmed: every step's
time, the total, and whether it succeeded. And the download of an image whose payload is exactly
256 KiB (262,144 bytes), 10 times: the erase, the transfer, the check, the total and the
throughput.

**The images.** They are made from the release node (checked to carry the tree's build id, also
when `FCN_NODE` names another node), stripped (`strip -o`) and packed with
[fcn_tools.image](../tools/fcn_tools/image.py): the factory image 1.0.0 in slot A of a new flash
(`fcn_flash factory`), the updates 2.n.0 (SocketCAN) and 3.n.0 (UDP), n the update's number.

**Each update**, one after the other: the board is started through fcn_boot
(`fcn_tools.node.Board`) with the product's options, so the trial's own window of 5 s of good
health stays in force. Once its first status frame is on the bus, `python -m fcn_tools.flasher
--can <bus> --report <file> <image>` makes the whole update into the slot that does not run (B,
then A, B, ...): boot_info, the sessions, erase, request_download, transfer, transfer_exit, check,
ecu_reset, wait_for_trial, read_version, extended_session_trial, confirm and
boot_info_confirmed. The Board starts the trial through fcn_boot after the ECUReset. The bench
then stops the board in order, reads the trial run's statistics, reads the flash both ways
(`fcn_flash info` and fcn_tools.flash must agree) and checks the reference's invariants, so the
next update begins from the image this one confirmed.

**The times.** Each step's time is the flasher's: `time.monotonic()` around the step in the
flasher's process, so it includes the bus and both hosts. The total is the sum of the steps: the
transfer and the erase make most of it, and between the check and read_version there are the
flasher's ecu_reset and wait_for_trial. wait_for_trial is the flasher's poll for the trial
([fcn_tools.flasher](../tools/fcn_tools/flasher.py), `_wait_for_trial()`): its first `22 FD 00`
50 ms after the ECUReset's answer, each request waiting the node's P2server of 50 ms, the next
50 ms after one that did not find the trial, and, after a request that went unanswered, the
wait for an answer still due (50 ms when none is). It is therefore the node's restart rounded up
to that poll, normally the first interval and one request, and not the restart itself. The
flasher's wall time adds its Python start-up; the time from the board's start to its first
status frame is the bench's, from before it starts fcn_boot to when its own listener has read
the frame, so it includes fcn_boot's start, the node's start-up and the bench's own wake-up.

**The node's restart** (`reset_to_trial`) is the node's own time, from its log: from the
download run's line `ECUReset: resetting (requested by the tester)`, written just before
`plat_reset()`, to the trial run's line `started by the bootloader: slot <slot> as a trial, ...`,
written at its start-up before the scheduler. Both are lib/log's stamps of the node's
CLOCK_MONOTONIC, in microseconds, and both runs are on the same host, so the two are subtracted as
they are. The interval holds the old run's end, the Board starting fcn_boot again (as a reset
into the bootloader would), fcn_boot itself (it validates the trial, counts its attempt in the
flash, copies the payload into a memory file checking its digest, and execs it) and the trial's
start-up up to its hand-off; it ends before the trial's tasks run, so its first status frame and
its first answer come later. A successful update whose logs lack either line, or have the
trial's before the reset's, is left out of the figure and counted
(`summary.updates_<transport>.reset_to_trial_refused`).

**When an update succeeds.** The flasher exits 0 with result `confirmed`; the download's run
ended by the requested reset (status 10) and the trial's run in order (status 0); the download
run's log has the erase of the image's size in 1 + ceil(size / 4096) steps, the check in 8 +
ceil(payload / 64) + 1 steps, and the reset for the tester; the trial run's statistics have the
hand-off of the target slot as a trial, attempt 1, of the new version, and the confirm state
CONFIRMED; and the flash holds the new version in the target slot. Who confirmed (the routine, or
the node itself if its 5 s came first) is recorded and counted. A run that ends in a reset writes
no statistics by design, so the download run's account of the download is its log; the node's own
count of blocks and write jobs comes from the 256 KiB downloads below.

**A failed update** is kept with the flasher's whole report, the exit status of each run and the
last lines of its stderr, and is never repeated. The campaign goes on from whatever the flash then
holds if an update can begin there (an image confirmed, no trial pending), and stops otherwise.
The summary gives the requested, attempted and succeeded counts, the distributions are those of
the successful updates, and a result that holds a failure ends with exit status 5, so that the
final runs stop there until someone has looked at it. The verification of phase 6 planted a
flasher that corrupts the image and saw the update and the download counted as failed, with the
failed step, and the status 5.

**The 256 KiB image.** The payload is the stripped release node padded with zero bytes to 262,144
bytes, so the image (262,400 bytes with its header) is a program. Each download uses a fresh flash
with the factory image in slot A and a node started directly (no bootloader), and `python -m
fcn_tools.flasher --address 0x102000 --no-reset`: the steps up to the check, which commits the
image as the trial. The node is then stopped in order, so its statistics count the download: the
bytes, 257 blocks and 257 write jobs with their mean time, the erase job (66 steps) and the check
job (4105 steps), `transfer_us`; all of them are checked. Two throughputs are given, the
flasher's (bytes over the transfer step) and the node's (bytes received over `transfer_us`). After
the last download the board is started once through fcn_boot on that flash, and its statistics
show the image starting as the trial in slot B, attempt 1.

**Conditions and counts.** One bench at a time on an idle machine; SocketCAN first, then UDP; the
node's telemetry on; the 256 KiB downloads over SocketCAN. 50 updates over SocketCAN give the
medians and the 90th percentiles of each step, 10 updates over UDP and 10 downloads the medians
only. The success count is out of 50 and 10, as the brief asks; it is no failure rate to quote
to a part per thousand.

**What it says about a microcontroller.** The steps, their order and the counts (bytes, blocks,
steps, slots, versions) are the node's own and would be the same on a target. So is every
success: a stall of the host past the node's watchdog (500 ms) or the ISO-TP timeout (1 s) can
fail an update, and the bench counts it and keeps its record, but nothing the host does makes
one succeed, so the updates counted as succeeded hold whatever the host did.
The times are host times: the transfer is set by the diagnostic task's budget of 2 events per 1 ms
tick, which a target with the same tick keeps; the erase by the modelled flash (45 ms per 4 KiB
sector, each wait ending at a tick); the node's restart (`reset_to_trial`) is the end of a host
process, fcn_boot as a host process started again by the Board (memfd and exec, not a jump) and
the trial's start-up on the host; wait_for_trial is the tester's poll for the trial, a choice of
the flasher's and no time of the node's; and the tester's Python adds its turnaround to every
request.

**Results.** The final run is [results/updates.json](../results/updates.json), drawn in
[results/updates.png](../results/updates.png). The bytes, blocks and steps do not depend on the
host. A success holds whatever the host did, since a stall past the 500 ms watchdog or the 1 s
ISO-TP timeout can only fail an update. The times are host timing.

- *Updates.* All 50 over SocketCAN and all 10 over UDP succeeded
  (`summary.updates_<transport>.succeeded`), versions 2.1.0 to 2.50.0 and 3.1.0 to 3.10.0 into
  slots B and A in turn, each confirmed by the routine
  (`campaigns.<transport>.figures.confirmed_by`: the routine 50 and 10, the node 0). The image
  was 252,560 bytes in 247 blocks. Every download
  run ended with status 10 and every trial run with 0, every download log had the erase in 63
  steps and the check in 3952, and every trial started in its target slot as a trial, attempt 1,
  and ended CONFIRMED (`campaigns.<transport>.records`).
- *Times over SocketCAN* (p50, p90, max; `summary.updates_socketcan`): total 23.3, 23.4 and
  23.4 s; erase 2.84, 2.85 and 2.89 s; transfer 20.4, 20.4 and 20.5 s; check 4, 5 and 49 ms;
  wait_for_trial, the tester's poll for the trial (its first request 50 ms after the reset's
  answer), 0.052, 0.052 and 0.053 s; confirm 3, 3 and 48 ms. The transfer ran at 12,368 bytes/s
  at the median (`transfer_throughput`). The node's restart (`reset_to_trial`, host timing, by
  the node's own log stamps) took 4.72, 5.49 and 7.76 ms, and no update was left out of it
  (`reset_to_trial_refused` 0).
- *Times over UDP* (p50 and max; `summary.updates_udp`): total 23.4 and 23.4 s, erase 2.84 and
  2.85 s, transfer 20.4 and 20.5 s, check 4 and 4 ms, wait_for_trial 0.052 and 0.053 s, confirm
  3 and 4 ms, the transfer at 12,354 bytes/s at the median; the node's restart 4.57 and 5.38 ms,
  no update left out of it.
- *Around the steps:* the flasher's wall time, with its start-up, p50 23.7 s on both transports;
  the board's start to its first status frame 14 ms at the median on both
  (`campaigns.<transport>.figures.flasher_wall_s`, `start_to_ready_s`).
- *The 256 KiB image* (262,400 bytes): all 10 downloads committed
  (`summary.big_image.succeeded`), each with 257 blocks and 257 write jobs, the erase job in 66
  steps and the check job in 4105 (`big_image.records`); erase p50 2.98 s, transfer 21.2 s,
  check 3 ms, total 24.2 s; 12,371 bytes/s by the flasher's count and 12,370 bytes/s by the
  node's at the median (`summary.big_image.transfer_throughput`,
  `big_image.figures.node_transfer_bytes_per_s`), the mean write job p50 4.00 ms
  (`big_image.figures.write_job_mean_ms`). Started through fcn_boot afterwards, the image ran as
  the trial in slot B, attempt 1 (`big_image.booted_afterwards`).

**Command.** `python bench/updates.py`; `--socketcan-updates`, `--udp-updates`, `--big-downloads`,
`--big-payload` and `--big-transport` change the plan.

## power_loss: the power-loss campaign

**What it measures.** Whether a loss of supply in the middle of an update ever leaves the board in
a state the design does not allow, or unable to boot and be updated again, over at least 1000
cuts made on the real programs: fcn_flash, fcn_boot, and the node's flash task under the FreeRTOS
scheduler, serving a tester's download over the bus. The figures are counts: trials per class and
per operation; what each cut left (the state before the operation or after it, and how much of
the torn operation was done: none, some or all of its transitions); which state the board came
back in and what its first start did; and how many trials failed a check, each expected to be 0.
It also records the wall time of each trial and of the campaign, CLOCK_MONOTONIC in the process
that ran it, while the trials run in parallel: host figures.

**The trials.** Each trial copies a base flash, runs one sequence of the update with the supply cut
in one of its flash operations, starts the board again through fcn_boot as after a loss of
supply, and makes the next update. Three classes:

- **stage**: `fcn_flash stage` of a 9256-byte image, 44 operations: the BEGIN record (a 96-byte
  record program and an 8-byte commit-field program), 3 sector erases, 37 page programs (the last
  of 40 bytes) and the COMMIT record. The node's own image (252,560 bytes in the final run,
  `images` in the result) would make 1053 (2 + 62 erases + 987 pages + 2), too many to cut each
  several times.
- **download**: the same 44 operations, made by the node's flash task for a tester's download.
  The check routine's validation only reads, so a cut "in the validation" is a cut at the start of
  the COMMIT record's first program.
- **boot**: the bootloader's attempt and the node's CONFIRM record of a trial that runs and
  confirms itself after the product's 5 s window; and the three attempts and the bootloader's
  ROLLBACK record of a trial that crashes at every start.

Each class also runs at log positions where its record is the first of a metadata sector, and so
first erases a sector that still holds 32 older valid records (the log filled by a history of
crashing trials rolled back). Each operation of a sequence (a cell) is cut a fixed number of times,
each with its own seed drawn from the plan's seed: 8 for stage (50 cells), 4 for download (50
cells), 33 for boot (14 cells), 1062 trials, in an order shuffled from the seed (20261123). Every
cell is cut exactly that many times by construction (`fcn_tools.powerloss.make_plan()`), and the
result's rows show it. Not in the campaign: the adoption of a factory flash, which the reference
does not cover (lib/boot's unit campaign does), and REJECT and FALLBACK, which need a damaged
image (test_update.py has them).

**How a cut is made, and why the parallel workers change no outcome.** Every cut is armed on a
command line: `--flash-cut N:SEED` of fcn_flash, of fcn_boot, or of the node after fcn_boot's
`--`. N is the operation's number in that program's own run, and the tear is drawn from the seed by
lib/flash's SplitMix64. What a cut leaves is a function of the base flash, the sequence, N and the
seed, never of the host's clock; no cut is armed at run time. The trials run in 8 worker processes,
each with its own flash file, retained cell, working directory and UDP ports; the images and bases
are only read. The host's timing can change when things happen, not what is written: a host that
holds the node up for longer than a health period restarts a trial's window of good health, and
the bench waits up to 30 s for the confirm. A stall longer than the node's watchdog (500 ms) or a
protocol timer (ISO-TP, 1 s) does fail a trial: the node's evidence goes into the trial's message,
and the trial is kept, never repeated. The only repeated start is one where fcn_boot finds the
flash or the cell still locked by the run before it (status 1, "in use"), which ends at its first
open and writes nothing; such starts are counted.

**The checks after every cut**, in this order; a failure of any is kept with the trial's seed and
its `--replay` spec:

1. The run ended as a power loss (status 12), and its FATAL line names the operation drawn: its
   number in the run, its kind, length and address, and the seed.
2. `fcn_flash info` and fcn_tools.flash read the flash the same.
3. `check_invariants()` holds.
4. The state (both slots' states, the newest record's number and event, the attempts used) is the
   one before the operation or the one after it, both written from docs/update.md's state machine
   in [fcn_tools.powerloss](../tools/fcn_tools/powerloss.py).
5. Every start after the cut, until a confirmed image runs, does what `expected_boot()` says and
   leaves the flash as the state machine says, checked from the image's own report: the node's
   hand-off and reset cause (POWER_ON after the cut), the crash payload's log line, or fcn_boot's
   exit 42 for an image that is no program.
6. A trial is started at most three times in all, counting the starts before the cut, and never
   more often than attempts were counted for it.
7. The next update succeeds and confirms: a staging of the node for stage and boot, and for
   download a download of the node with the flasher, which resets the node and confirms the trial.

Before the campaign each sequence also runs once without a cut: the operation counts of fcn_flash
or of the node and the state at the end must match the model, or the bench stops. The summary
separates the invariant violations (checks 2 to 6) from cuts not where drawn, failed next updates
and the bench's own errors. A result with a failed trial is written and the bench exits 5. The
verification of phase 6 planted three defects in a scratch copy and saw each flagged in a --quick
campaign: a cut that ends the run with status 0 instead of 12 (every trial failed check 1), a
reference that wants one attempt more for a trial (check 5), and a reference whose invariants
refuse any attempt used (check 3).

What the host can still do to a trial, the verification's rehearsal showed. At about a fifth of
the default (248 trials in 8 workers on an otherwise idle machine, the 1-minute load average 5.2
at the campaign's end from its own workers), one trial of the download class passed checks 1 to
6 and failed the next update: the node's hardware watchdog reset it during the flasher's
transfer ("not kicked for 501 ms"), and the flasher timed out. Its `--replay` alone, with the same
cut, tear and state, passed, next update included. The bench counts such a trial as a failed next
update (`follow_up_failures`, apart from the invariant violations), keeps it with its message and
replay, and exits 5: it cannot tell a host that stalled the node from a node that hung, and it
does not repeat a trial. A campaign of 200 download trials can therefore end with a few of them
(the final one had none); `--workers` fewer than 8 loads the host less and takes longer.

**Trial counts and why they are enough.** The boot operations get the most cuts because each of
them changes the metadata, and a one-unit program (an attempt, a commit field) has three outcomes,
all of which must occur; the result shows the tears per operation role. The campaign is not
exhaustive: lib/boot's unit campaign cuts every operation of every sequence at every position
(33,093 cuts). What this one adds is the real programs and files: the bootloader's starts and
hand-off, the node's flash task under the scheduler, the download over the bus, and an update after
every cut.

**What it does and does not say about a microcontroller.** What a cut leaves and the state the
board comes back in are decided by the flash model and the programs, not the host's timing, so
those counts hold for this code under lib/flash's tear model. That model has no weak or unstable
bits, no ECC, no erase suspend and no pre-programming; it tears a program in the order of its
units; and its flash is a file ([docs/update.md](update.md), the NOR model). Whether a trial
passes, the host can change in one direction only: a stall past the node's watchdog or a
protocol timer fails it (above), and nothing the host does makes a check pass, so a campaign
without failures holds whatever the host did, while a failure has to be replayed to tell the
host from the node. How often a start finds the files still locked by the run before it
(`lock_retries`) depends on the host's timing too. The times per trial are host times of parallel
processes and say nothing about a target.

**Results.** The final run is [results/power_loss.json](../results/power_loss.json), drawn in
[results/power_loss.png](../results/power_loss.png). What the cuts left and what the first start
did do not depend on the host. Whether a trial passed can, in one direction only (a stall fails a
trial; none passes one), so the 0 failures stand. `lock_retries`, the times per trial and the
wall time are the host's.

- *Trials.* 1062: 400 of stage, 200 of download and 462 of boot (`summary.trials_per_class`),
  every one of the 114 cells cut exactly 8, 4 or 33 times (derived from the rows of `trials`).
  Invariant violations 0, cuts not where drawn 0, failed next updates 0 and bench errors 0
  (`summary.invariant_violations`, `cuts_not_where_drawn`, `follow_up_failures`,
  `bench_errors`), and `failures` is empty: every trial passed checks 1 to 7, and every next
  update confirmed.
- *What the cuts left.* The state before the operation in 901 trials and the state after it in
  161 (stage 390 and 10, download 195 and 5, boot 316 and 146); a tear of all the transitions in
  378, of some in 299, of none in 331, and nothing to change in 54 (`trials`, columns `left` and
  `tear`; per role in `by_class.<class>.by_role`). Every role of the boot class saw all three
  tears; with 4 cuts per cell, the two commit-field programs of the download class saw two of
  the three each.
- *The first start after the cut* ran the confirmed image in slot A in 618 trials, rolled back
  to it (ROLLBACK) in 164, ran the trial in slot B in 251 (attempt 1 in 18, 2 in 199, 3 in 34),
  and ran the confirmed image in slot B in 29 (`trials`, column `boot`).
- *Locks.* No start found the flash or the cell still locked: `lock_retries` is 0 in all 1062
  rows of `trials`.
- *Times* (host, 8 workers in parallel): per trial p50 6.19 s (stage), 25.6 s (download) and
  6.31 s (boot), at most 6.24, 26.1 and 15.4 s (`summary.seconds_per_trial`); the whole campaign
  25.4 min (`summary.wall_time`, 1524.3 s), with the load average at 2.34 at its end
  (`provenance.host.load_average_at_end`).

**Command.** `python bench/power_loss.py`; `--workers`, `--seed`, `--stage-repeats`,
`--download-repeats` and `--boot-repeats` change the plan; `--replay CLASS:SEQUENCE:OP:SEED` runs
one trial of a result again and keeps its files.

## platform_timing: the host mechanisms

**What it measures.** The two host mechanisms the node's timing rests on, with the platform
self-test (tests/platform/plat_selftest, its own process):

1. *Tick accuracy.* The FreeRTOS POSIX port makes its tick with a relative sleep and so runs slow
   against the wall clock; platform/posix/posix_tick.c locks the tick count to CLOCK_MONOTONIC.
   Both are measured with a 10 ms periodic task: the effective tick period, the drift over the run,
   the catch-up, given-back and dropped ticks, the stalls of the whole process a witness thread
   saw, and the interval between the task's wake-ups.
2. *Simulated interrupt latency.* From a peripheral model raising an interrupt line to the task it
   wakes, for every raise (one every 250 µs, about the frame rate of a saturated 500 kbit/s bus),
   with signal delivery and with tick-hook polling (platform/posix/posix_irq.c), while a
   mid-priority task loads the scheduler.
3. *Interrupt storm.* The same line raised in a tight loop: every raise served, and handlers never
   stacked on a task's stack.

It builds the release preset first unless `FCN_SELFTEST` names a self-test; it measures only if
the self-test's build id (`plat_selftest --version`) and its own script are the tree's, and writes
a result only if every id the self-test reported in its runs still is (exit 4 otherwise, as for
every bench; before phase 8 it checked only after measuring, with exit 1). Phase 6 gave it the
load check of the other benches (exit 3, `--max-load`, `--allow-loaded`) and `--out`. Its summary
predates phase 6 (`percentiles()`, the same percentile rule, no standard deviation), and it keeps
its raw samples next to the build, not in the JSON. Its figures are those of this host's scheduler
and timers, which is exactly what they are meant to show; they say nothing about a microcontroller.

**Results.** The final run is [results/platform_timing.json](../results/platform_timing.json),
drawn in [results/platform_timing.png](../results/platform_timing.png): runs of 10 s, all host
timing.

- *Tick.* The stock port's tick ran 7.4 % long against CLOCK_MONOTONIC, an effective period of
  1074 µs, 742 ms behind the clock after the run, and the 10 ms task woke every 10.7 ms on
  average (`tick.stock`). The locked tick kept 1000 µs (an error of 0.0 %, a drift of −40 µs
  over the run), with no tick made up, dropped or given back, no stall of the process seen, and
  the 10 ms task's wake-ups 10.0 ms apart on average, 9.54 to 10.5 ms (`tick.locked`).
- *Interrupt latency*, every one of 40,021 raises with signal delivery and of 40,024 with
  polling: with signal delivery p50 28 µs, p99 118 µs, p99.9 270 µs, at most 418 µs, the line
  serviced 39,014 times by the signal handler and 985 times by the tick hook, the handler depth
  at most 1 (`interrupt.signal`); with tick-hook polling p50 542 µs, p99 1048 µs, p99.9 1371 µs,
  at most 2125 µs, about half a millisecond on average (541 µs) because the tick hook serves the
  line once a tick, in 9,995 task wake-ups (`interrupt.poll`). No raise was left unserved.
- *Storm* (5 s each): with signals 73,071,617 raises, 14.6 million a second, and 1,571,755 task
  wake-ups; with polling 140,943,895 raises and 5,001 wake-ups, one a tick; none unserved, the
  handler depth at most 1 with signals and 0 with polling, the stack's peak 6,584 and 6,520
  bytes of a host thread (`interrupt_storm`).

**Command.** `python bench/platform_timing.py` (4 runs of `--seconds` 10 and 2 storms of 5 s).

## target: the node and its bootloader on the Cortex-M3 (QEMU)

**What it measures.** The node and its bootloader built for a Cortex-M3 (the cm3 preset: -Os,
newlib-nano) and run on QEMU's mps2-an385, as the target tests run them
([tests/target](../tests/target), [tools/fcn_tools/qemu.py](../tools/fcn_tools/qemu.py)): every
QEMU process is a power-on of the board, the bootloader is loaded at 0x0 and the images reach
their slots only through the flash file, made by fcn_flash or, for the factory state, by
`fcn_tools.flash.factory_state()` ([target.md](target.md) describes the target, its boot and
what QEMU cannot show). Five workloads, each `--runs` times (default 5), each run on a new flash
file:

- *W1*: node A in lib/boot's factory state, adopted by the bootloader, running `--seconds` of
  guest time (default 60), across the tick count's wrap at 20 s;
- *W2*: node B staged by `fcn_flash stage` behind node A; its trial confirms itself after the
  5 s window and runs on to 8 s, so that a whole round of BMS_TaskStats follows the confirm's
  path; then a second power-on starts node B as the confirmed image;
- *W3*: the test payload that faults (tests/cm3/payload) staged behind node A; it faults in each
  of its 3 attempts, the bootloader rolls it back, and node A runs to 4 s;
- *W4*: an update over the bus. Node A's UART1 is on a UDP CAN bus of its own through the
  bridge (fcn_tools.canbridge), and the flasher downloads node 2.0.0 into slot B with
  `--slow-link --no-reset`. Node A is measured after the download, check and commit (*W4/A*),
  before a reset could paint its stacks again. The bench then asks for the ECUReset, reads the
  trial's version and confirms it with the routine, and measures the trial (*W4/B*). Recorded,
  none of them a time: the flasher's result, steps and NRCs, the bytes and blocks of the
  download, the trial's boot information and who confirmed it, and the bridge's counters;
- *W5*: a bus-off and its recovery in a trial. Node B is staged behind node A, and its trial
  runs with UART1 on a UDP CAN bus of its own through the bridge, which has `can.inject tx 32`
  armed behind the trial's first SYNC: the controller model destroys the trial's first 32
  transmissions, the controller goes bus off, the transmit task takes it through the hold-off
  and the restart, and the trial confirms itself by its own window once its periods are healthy
  again. The trial is measured after that confirm. Recorded, none of them a time: the guest's
  answer to the injection, the update monitor (`w5.monitor`: bus_off_periods, unacked_periods,
  not_active_periods, requested_period, window_restarts, with the state and periods_needed) and
  the controller's bus-off count and state (`w5.can`, from can.status on the bridge's sim
  port).

W1 to W3 run without a bridge, so the deep paths of can_rx, diag and flash (reception, ISO-TP
and UDS, a download and the slot writer) run in W4 only, and a bus-off in W5 only. A result is
written only when every W4 run exercised them: the flasher committed the whole image, one
answered block per 1,024 bytes, with its check step ok; the trial read as 2.0.0 and ended
CONFIRMED in slot B; and in each of W4's two starts the guest delivered at least the frames the
bridge took from the bus for it; and when every W5 run did: the guest carried out the injection,
the monitor counted at least one period with a bus-off, and the trial ended CONFIRMED.
Otherwise the bench exits with status 1 and writes nothing. A failing run is refused in words
that name its workload ("W5 run 1: W5 did not exercise the paths it reports: ...", or W4's);
the check of the whole result ("W4/W5 did not exercise the paths it reports") also refuses one
without a W4 or a W5 run. The result's `limits` say what the bus of these runs is not: its
timing is the model's in QEMU's real time, the bus carries neither load nor flood, and the
acknowledgement is modelled. A W4 run that a stall of the host failed (in the flasher's step or
in one of the bench's own steps after the reset) is repeated once, as a run with an unexpected
WATCHDOG start is.

At the end of each node run the bench stops the CPU over QMP and copies guest memory out
(`memsave`), as [tools/fcn_tools/cm3node.py](../tools/fcn_tools/cm3node.py) reads it:

- *Task stacks, two methods*, for the 7 tasks and IDLE. Method A is the node's own:
  plat_stack_task() ([platform/cm3/cm3_stack.c](../platform/cm3/cm3_stack.c)), the kernel's
  high-water mark of the frame's task, the figure plat_stack_report() gives for it, from the
  last BMS_TaskStats of each task the node sent. Its frames go onto the controller model's wire,
  UART1, and so in uart1.bin and, in W4 and W5, on the bus: QEMU's file of UART1 in W1 to W3,
  the bridge's copy of what the guest wrote in W4 and W5 (W4/A's up to the stop before the
  reset, W4/B's from the trial's start in the same file).
  The stack report that plat_reset() prints is not used, because it comes only before a reset
  and a run here ends in a power-off, as a run of the node does. Method B is the host's: each
  stack, found by its symbol in the node ELF, copied out and scanned for the kernel's 0xA5
  paint. B is read after A's last frame of a task, so A <= B; the bench records B - A per run,
  and the summary its smallest and largest value over all tasks and runs. The methods must agree
  in every run, A <= B <= A + 64 B (what a task can push after A's last frame without reaching
  deeper code, as tests/target/test_node_cm3.py asserts): a run in which they do not means that
  one method read the wrong thing, and the bench writes no result.
  Per task the result gives the configured bytes (2,044 or 2,048 of a 2,048-byte task stack,
  1,020 of IDLE's 1,024, as the port aligns its top word down to 8: the whole array when its
  last word already lies there, as the flash and diag tasks' do in this build), the peak by each method in each run, the maximum
  over all runs, per workload the maximum and the spread (max - min over that workload's runs,
  the repeatability: the workloads run different paths, so no spread is taken across two), and
  the margin: configured - maximum peak - 64 B. The 64 B are an exception frame and the port's
  context save, which may not have landed at the deepest point. A margin below 0 is a finding,
  which the bench reports and does not hide: the result is written with it
  (`margins_below_zero`, which also takes the main stack's and the bootloader's) and the exit
  status is 5, as updates' and power_loss's are for theirs, so that run_all.py stops there. Each
  task's `covered_by` names what W4's and W5's records covered (W4/A's download, check and
  commit, W4/B's reset into the trial and its confirm, W5's bus-off and recovery in a trial),
  and the result's `not_exercised` member says what W1 to W3, W4 and W5 ran; no task carries a
  mark of what did not run. The main stack, the counters and the bootloader's cases are given
  per workload in the same way.
- *The main stack (MSP)*: main()'s peak before the scheduler, as the node recorded it, and the
  handlers' peak since the first task started, from the paint of the copied main stack (the
  first task paints it again, [platform/cm3/cm3_stack.h](../platform/cm3/cm3_stack.h)). Next to
  them, `msp.model_static_chain_bytes`: GCC's count, not a measurement, of the deepest chain of
  static frames from each of cm3_can.c's handlers through the functions of cm3_can.c and
  lib/can's can_ctrl.c. The bench compiles the two objects again by the cm3 build's own compile
  commands with `-fstack-usage -fcallgraph-info=su` into its work directory, and refuses (exit
  status 4) if their code is not byte for byte the build's objects'. Calls out of the two
  objects are listed and not counted, so a chain is the model's share of a handler's need, not
  the whole of it.
- *The node's counters*, those of plat_reset()'s "counts:" and "can model:" lines, copied out for
  the same reason as the stacks: the log ring's lines, dropped lines and bytes (expected 0) and its
  peak; the CAN driver's frames done, aborted and refused and the transmit ring's drops on the wire
  (`counters.can`: `done`, `aborted`, `refused`, and `wire_tx_dropped`, which is cm3_can_stats_t's
  `mirror_dropped`); the controller model's transmitted frames and failed transmission attempts
  (`model_tx_frames`, `tx_attempts_failed`); and heap_4's free and minimum ever free bytes. The
  receive side's counts are W4's, under `w4` (each start's `rx_delivered` against the bridge's
  `frames_in_synced`), and the bus-off's W5's, under `w5`. heap_4 sets its heap up at the first
  pvPortMalloc(); a run in which it was never set up reads 0 for both, and heap_4 then has no
  minimum ever free to report: `counters.heap` keeps the readings as they were, says which runs set
  the heap up (`set_up`, `set_up_in_runs`) and gives `minimum_ever_free_bytes` over those runs only,
  null when none did. The summary gives `heap_set_up_in_runs`, and `heap_minimum_ever_free`
  (heap_4's own reading, the smallest over the runs that set the heap up) only when one did; no
  figure stands in for it.

From the consoles and uart1.bin, for every start: the bootloader's own stack peak ("stack peak
n of 8192 bytes"), put in one case by its select line (factory adopt, confirmed, trial,
rollback); and the boot record: the reset cause, the select line, the image's hand-off as the
image logged it (slot, mode, attempt, image, event) and its VTOR at entry, with the BMS_BootInfo
and BMS_NodeInfo of each node run. These are functional facts. From the build, before the first
run: `size -A` of the bootloader and both node ELFs; per library, the bytes its .text, .rodata,
.data and .bss input sections occupy in the link, from the link map (the preset's flags); the
largest .bss symbols; and each region's use against its size in
[the memory map](target.md#the-memory-map), its budget: BOOT 64 KiB (the bootloader's loaded
bytes), RAM 127.75 KiB (.data, .bss and the main stack of each program), and a slot's payload,
1 MiB - 256 (each node's raw payload). The string literals are not in any library's rodata: with
-fdata-sections they sit in mergeable sections (.rodata.<function>.str1.1), which ld merges
across the whole program, and its map lists each at its size before merging, all but one at the
address where the next input starts again. An input section is therefore counted at the bytes it
occupies (up to the next one's address), and the merged strings and constants are one row of
their own (`merged_sections`), with the alignment fill another; in each allocated output
section the libraries, that row and the fill add up to exactly the size `size -A` gives. A map
whose sections differ from its ELF's (a stale or a foreign .map) writes no result, and a missing
map refuses the bench before it measures anything (exit status 1, as a missing ELF does).

lib/boot's two objects, boot.c.obj and boot_writer.c.obj, are also given one by one
(`sizes.lib_boot_objects`), in two figures that are not the same thing. *Compiled*: what
`arm-none-eabi-size` gives for each object file of the cm3 build, its text (the code and the
read-only data, string literals included, of every function in it), data and bss; these are the
figures docs/update.md quotes as lib/boot's code size, and the summary's
`lib_boot_object_text_compiled`. *Linked*: per program (the bootloader and both nodes), the bytes
each object takes in that program's link, from its map, by the rules of the per-library rows
(text, rodata, data and bss; its strings in the merged row, the fill in its own), so that, per
program, the objects add up to libfcn_boot.a's row (the summary's `lib_boot_object_text_linked`
gives their .text). Linked is smaller than compiled: the preset compiles with
-ffunction-sections and -fdata-sections and links with --gc-sections, so a program keeps only the
functions and data it reaches (the bootloader links no part of boot_writer.c.obj, as it writes
no slot), and the strings of an object are merged across the program and counted in no object.
The object files are tied to the links the maps describe: each must be, byte for byte, its member
of the archive the maps name, and that archive must not be newer than an ELF linked from it;
otherwise the bench refuses before it measures anything (exit status 4).

**The one QEMU figure.** The test payload `loop` runs 20,000,000 iterations of `subs; bne`
(40,000,000 instructions, written in assembly so that the compiler cannot change them) against
timer 0, five times per run, and logs the counts; instructions per microsecond of timer 0
follow. It is stored under `qemu` with its note, and in the summary under `qemu` alone: it is
how fast QEMU ran guest code on this host, and it is the measured reason why no time of the node
on QEMU is a figure (a 25 MHz Cortex-M3 retires at most 25 instructions a microsecond). It is
never a figure of the node.

**Provenance.** The binaries are the bootloader ELF, both node ELFs, the ELFs of the two test
payloads the bench starts (the loop, and the payload that faults in W3) and fcn_flash. An Arm
ELF cannot be run with `--version`, so `results.binary_build_id()` reads its build id from the
bytes of its `fcn_build_id` symbol; the bench refuses (exit status 4) before it starts QEMU if
one of them, or the bench script, is not the tree's, if a raw payload it packs is not the
loaded bytes of the ELF it checked, or if the model's two objects are not the code their
compile commands make (above). The reported build ids are every `build <id>` line the
consoles printed (the bootloader at every start, the node, and every start of a test payload,
which logs "payload <kind>: build <id>"): W3's boot records and its trial peaks of the bootloader
come from consoles tied to the tree as the node's are. The config records QEMU's and the toolchain's
versions, the preset's flags, newlib-nano and "icount off". Unless `--no-build`, the bench first
runs `scripts/build.sh cm3 release` (the cm3 programs and fcn_flash).

**The plot.** target.png has two charts in bytes and shares, none of them a time: per task, the
configured stack, the maximum peak over all runs by each method (labelled "peak, method A (the
node's own report), max over runs" and "peak, method B (0xA5 paint scanned by the host), max
over runs"), a dashed line 64 B below the configured top (the margin is the gap from the higher
peak up to it, and is written above each bar); and each region's use as a share of its budget,
with the bytes beside each bar. A task whose deep paths did not run would carry a note under its
name; in a result the bench writes, which needs W4 and W5 to have exercised them, none does. The
footnote names the records the maxima are over: 5 runs each of W1, W2, W3, W4/A, W4/B and W5.

**Not measured.**

- Any time. QEMU runs without -icount, as fast as the host lets it: no CPU load (TaskCpuShare is
  a QEMU artefact and is left out), no WCET, latency, boot or flash duration; the console's time
  stamps are dropped from every line the result keeps. Durations only pace a run (the guest
  seconds of W1, the waits for a console line).
- Bus timing: the model's, in QEMU's real time; no figure. lib/can's controller model gives
  every frame its time at 500 kbit/s in guest time, which follows the host's clock without
  -icount, and the link to the bridge carries frames at a rate set by QEMU and the host. A
  late wake-up of the model, which it resynchronises and counts (`late_resyncs`, plat_reset()'s
  "can model:" line), grows with ordinary TIMER1 latency in QEMU even on a quiet host, so it
  does not indicate a stall; the target's result does not carry it. The result's `limits` say
  so, with "no bus load or flood on the target" and "acknowledgement is modelled, as on the
  host".
- A worst-case stack bound. A high-water mark is the deepest point these runs reached. The deep
  paths that need a bus (reception, ISO-TP and UDS, diagnostics, a download over UDS and the
  flash task's slot writer) run in W4's update, one per run, not in every path they could take,
  and the frames of the bus reach the node at the link's rate, not the bus's
  ([target.md](target.md#what-qemu-cannot-show)).
- The confirm's CAN conditions made false, other than by W5's bus-off. The controller model
  acknowledges the node's frames, as no peer on a UDP bus can, and nothing disturbs the bus in W2 or
  W4, so the trial's CAN conditions (error active, without a bus-off, acknowledged frames) hold
  there as the model's verdict on an undisturbed bus, and those confirms prove the supervision part
  only; W5's injected bus-off shows the bus-off condition evaluated (the result's `not_exercised`).
  The trial under an unacknowledged bus is a test, not a workload (tests/target/test_update_cm3.py,
  `test_a_trial_nobody_acknowledges_does_not_confirm_until_heard`).
- The fault handler's own stack, and power cuts on the target.
- Anything about silicon: priority bits, VTOR enforcement, XIP while programming, UART baud.

What a run of fixed guest time holds (frames, log lines) depends on the host, as on the host
build. A start after a WATCHDOG reset that no workload causes is taken for the host's load (a
stall of about 0.4 s lets the node's 500 ms watchdog expire, as the target tests describe): that
run is repeated once and recorded (`repeated`); a second one writes no result.

**Results.** The final run is [results/target.json](../results/target.json), drawn in
[results/target.png](../results/target.png), from the committed tree 5694d61 (`build.tree`;
results committed as 42d201c) with the defaults (`config.runs` 5), at a 1-minute load average
of 0.49 (`provenance.host.load_average_at_start`, `loaded` false). One run was repeated: W5's
fourth, after a WATCHDOG start that no workload causes, taken for the host's load; its repeat
passed (`repeated`). [target.md](target.md#the-measured-figures) has every figure with its
member. In short:

- *Stacks.* Methods A and B differed by 0 to 64 bytes (`summary.method_b_minus_a_min` and
  `_max`), the 64 in one record, health's in W4/B's fifth run (`stacks.health.b_minus_a_bytes`),
  at the bound the bench allows; in every other record they agreed exactly. No margin is below 0
  (`margins_below_zero` empty); the smallest is the flash task's, 620 bytes, its peak 1,364 of
  2,048 reached in W4/A and W4/B (`summary.smallest_task_margin`, `stacks.flash.peak_b_bytes`;
  1,340 in W2 and W5, 1,020 in W1 and W3). Per task the largest peak (`summary.task_peak_max`)
  and its margin (`summary.task_margin`): health 1,012 and 968 (method A's largest 980), can_tx
  740 and 1,240 (740 only in W5, 292 in every other workload), diag 556 and 1,428 (500 in W4/A,
  556 in W4/B, 260 to 276 in W1 to W3 and W5), process 516 and 1,464, sensor 292 and 1,688,
  can_rx 260 and 1,720, IDLE 196 and 760. No task carries a not-exercised mark; each one's
  `covered_by` names W4/A's, W4/B's and W5's records. Within a workload the peaks spread by 0
  bytes, except process (16 in W4/A), health (32 in W4/A; in W4/B 0 by method A, 64 by B) and
  diag (16 in W1 and W3, 8 in W4/A, 64 in W4/B)
  (`stacks.<task>.peak_[ab]_bytes.by_workload.<W>.spread`).
- *The main stack*, 4,096 bytes: 936 in main() before the scheduler, in W5's fifth run (840 in
  every other run, `summary.msp_main_before_scheduler_peak`,
  `msp.main_before_scheduler_peak_bytes`), and 744 in the handlers (`summary.msp_handler_peak`);
  a margin of 3,096 after the 64-byte reserve, from main()'s 936, the higher of the two
  (`summary.msp_margin`). Per workload the handlers' peak was 600 (W1, W2, W3), 744 (W4/A), 680
  (W4/B) and 704 (W5) (`msp.by_workload`), against 224 in W1 to W3 of the result before the
  controller model ran in the guest (`msp.pre_m8_handler_peak`, tree 10be65f). GCC's count of
  the model's static chain is 648 bytes from UART1_RX_Handler, 536 from TIMER1_Handler and 528
  from IRQ31_Handler (`msp.model_static_chain_bytes`), a count, not a measurement. The
  bootloader's 8,192 peaked at 1,376 (factory adopt and rollback) and 1,212 (confirmed and
  trial) (`summary.bootloader_peak`).
- *W4*, in each of its 5 runs (`w4.runs`): the flasher's result "committed", 72,288 bytes in 71
  blocks of 1,024 data bytes, all 71 answered, no NRC; the trial read as 2.0.0, confirmed by the
  routine, CONFIRMED in slot B. The guest delivered every frame the bridge took from the bus for
  it, 10,389 in W4/A and 8 in W4/B (`reception`: `rx_delivered` against `frames_in_synced`), and
  the bridge counted no transport overflow, no frame dropped offline, no bad link block and no
  overflow of its bus socket (`bridge`).
- *W5*, in each of its 5 runs (`w5.runs`): the guest carried out the injection ("tx_errors" 32);
  the update monitor ended CONFIRMED with `bus_off_periods` 1, `unacked_periods` 1,
  `not_active_periods` 1, `window_restarts` 0 and `requested_period` 51 against
  `periods_needed` 50; can.status gave `bus_off` 1, state active, TEC and REC 0.
- *Counters.* heap_4 was never set up in any run (`summary.heap_set_up_in_runs` 0), so there is no
  heap figure. The log ring dropped nothing (`summary.log_dropped_lines` 0) and peaked at 143
  bytes (`summary.log_ring_peak`). The driver refused no frame and the wire's transmit ring
  dropped none (`counters.can`: `refused`, `wire_tx_dropped`); it aborted frames only in W5, 3
  to 6 per run (`aborted`), whose 32 failed attempts are the injection's (`tx_attempts_failed`,
  0 in every other workload). The frames done differ between the runs of a workload, as a run's
  frames depend on the host (`counters.can.done`, spreads 15, 11, 13, 5,720, 62 and 17 in W1,
  W2, W3, W4/A, W4/B and W5; W4/A's count follows how much guest time its download over the link
  took, which the host decides).
- *Regions* (`regions`): BOOT 22,788 of 65,536 bytes, RAM 11,384 (the bootloader) and 88,032
  (each node) of 130,816, a slot 72,032 of 1,048,320.
- *QEMU* ran a median of 1,472.5 guest instructions per microsecond of timer 0 (`summary.qemu`;
  1,155.4 to 2,114.9 over the 25 loops, `qemu.instructions_per_virtual_us`), QEMU's figure on
  that host, never the node's.

The run took 635 s of host time, its build step included (the bench's last line, "bench run
time 635 s (host)"; a time, so in no member of the result).

**Command.** `python bench/target.py` (5 runs of W1 with 60 s of guest time, W2, W3, W4 and W5,
and the loop; `--runs`, `--seconds`).

## What the figures do not say

- **The task table's execution-time budgets stay design figures.** app/task_table.c's budgets are
  for a Cortex-M3 class target, and phase 6 has no target: it runs on the host. What it measures
  instead is the host run time per task, from FreeRTOS's run-time statistics and the node's trace
  (node_timing), which says nothing about a Cortex-M3. Phase 7 builds the node for a Cortex-M3
  under QEMU, which is not cycle-accurate either: without -icount it runs as fast as the host
  lets it, a median of 1,472.5 guest instructions per microsecond of timer 0 in the final run,
  where a 25 MHz Cortex-M3 retires at most 25 (`summary.qemu` in
  [results/target.json](../results/target.json), QEMU's speed on that host and never the node's;
  [target](#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu)). -icount does not mend
  it: with sleep=off SysTick ran at half the rate of timer 0 when it was tried, so the kernel's
  tick and the node's time would disagree by a factor of 2, and sleep=on is real time anyway
  ([tools/fcn_tools/qemu.py](../tools/fcn_tools/qemu.py)'s module text; the finding has no
  figure in the results). "Schedulable" therefore still means: schedulable as long as no job
  runs longer than its budget ([docs/architecture.md](architecture.md#schedulability)).
- **A release can come before its tick was due.** As described under node_timing, a tick that
  posix_tick.c made up for one that was only late puts the kernel's tick count one tick ahead of
  CLOCK_MONOTONIC from the moment the late one is taken to the next tick boundary, where it is
  given back ([bug 011](bug-log.md#011-a-tick-made-up-for-a-late-one-kept-the-count-a-tick-ahead-of-the-clock)).
  A task released in that time is released less than a period before its tick was due;
  node_timing counts those jobs. Two late ticks taken in the same period put the count two
  ahead, and a task released at the second one to two periods early; node_timing counts those
  apart (`released_more_than_a_tick_early`) and gives the longest stretch with the count ahead
  of the grid. In the final run it counted 9 sensor jobs, under the flood and during the
  downloads on both transports, and one health job in the UDP downloads, each less than a tick
  early, and none on the idle bus. The platform's long-run tick period (platform_timing) is not
  affected.
- **Host stacks are not target stacks** (node_timing), and the target's are the deepest points its
  runs reached, not bounds, the bus's paths reached by one update and one bus-off per run (target),
  **the recovery sequence is the model's** (bus_off), **the 2048-byte block is a projection**
  (isotp_throughput), and **the power-loss counts hold under lib/flash's tear model** (power_loss).
- **A failure can be the host's; a success is the node's.** A stall of the host past the node's
  watchdog (500 ms) or a protocol timer (ISO-TP, 1 s) resets the node or ends an exchange, and
  the update or trial fails: updates and power_loss count and keep it (exit status 5), the other
  benches then write no result. No stall makes a check pass, so a count of 0 failures, and every
  update counted as succeeded, holds whatever the host did. The counts of what happens in a
  stretch of time are the host's in the same way as its times: the jobs and frames of a run of
  fixed length, the ticks node_timing reports dropped and the jobs it reports released early,
  and power_loss's `lock_retries`.
- **The load check is blind to Windows.** The load average counts only the processes of the WSL
  VM; the final runs are made with the laptop otherwise idle.
- **The wall clock steps under WSL2**, which can cost the observers' timing figures a few frames
  per run, never silently (they are counted); in the final runs node_timing and bus_load saw no
  step.
- **The VM's clock is not always Windows' clock.** Over the final runs and in the checks before
  them the guest clock kept Windows' time to within about 0.04 %; on two earlier boots it ran
  about 3 to 6.5 % slow, for a reason not known ([the clocks of a run](#the-clocks-of-a-run)).
  Every figure here is on the VM's clock, and none corrects for it.

## The final runs

The lead runs every bench on the committed tree, alone on the machine, so that every result's
provenance names a commit and no other work shares the host:

1. Commit everything; nothing else runs (`uptime` shows a load average below 1.0, `ps` no leftover
   node, test run or busy loop); `scripts/vcan-up.sh` has made vcan0.
2. `python bench/run_all.py` (`--list` shows the plan). It refuses to run from another checkout
   than the one fcn_tools is imported from (exit status 4), and a tree with uncommitted changes,
   the submodules' included. It builds the release preset once and runs the benches one at a time
   in this order, each once the load average is at or below 1.0 again (at most 15 minutes of
   waiting), stopping at the first bench that fails or reports a finding (`--from NAME` resumes
   there, `--only NAME` runs one bench): node_timing, bus_load, bus_off, isotp_throughput,
   updates, power_loss, target, platform_timing (run_all.py's `PLAN`). The benches whose figures
   are host timing run first; then the power-loss campaign, which runs parallel workers and whose
   checks read no clock of the host's (a host stall can still fail a trial); then target, whose
   figures are bytes and counts of the Cortex-M3 build on QEMU, not times, but whose runs a host
   stall can still reset through the node's watchdog (it repeats such a run once); and
   platform_timing, the measurement of the host mechanisms the others rest on, closes the run.
3. Commit results/ with a message naming the commit the results were measured on.

[bench/README.md](../bench/README.md) gives each bench's expected duration: phase 6's seven
measured in the verification's rehearsal and extrapolated to the default, target's from its
final run.

The final runs of phase 6's seven benches followed this procedure on commit 529f1de with a clean
tree, on 2026-11-28 EST, before target existed (its result is from the tree 5694d61, committed as
42d201c: [target](#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu)), with the laptop on AC
power the whole time (Windows' PowerLineStatus Online, logged every minute), each bench started
by bench/run_all.py with `--only` or `--from` in the order above, target left out;
results/ was committed as 8daa82c, whose message names 529f1de. run_all's own summary, each
duration with the bench's build and setup: node_timing 12.8 min (05:54:20 to 06:07:53) and
bus_load 3.1 min (to 06:11:14); bus_off 54.3 min (07:12:17 to 08:06:46); then isotp_throughput
1.1 min, updates 28.1 min, power_loss 25.6 min and platform_timing 1.1 min, from 08:09:00 to
09:06:06, platform_timing after a wait of 60 s for the load average to fall below 1.0 after the
power-loss campaign. Every one exited with status 0. A first bus_off run, from 06:11:14 to
07:05:43 (exit status 0), overlapped a Modern Standby of about one second (06:32:56 to 06:32:57,
System log, Kernel-Power events 506 and 507, reason Lid). No result may come from a window that
overlaps a standby, so that run was not used, and bus_off was run again after a restart of WSL
and a clock check ([the clocks of a run](#the-clocks-of-a-run) gives both checks). Windows logged
no Kernel-Power event 506 or 507 inside the windows used, 05:54:20 to 06:11:14 and 07:12:17 to
09:06:06. Every result's provenance names commit 529f1de with no modified files, which also
means that the submodules were at the commits the tree records and unmodified; every binary it
measured, platform_timing's self-test too, carries that commit as its build id; and none is
marked loaded: the 1-minute load average at the benches' starts was 0.16 to 0.86
(`provenance.host.load_average_at_start`). No start of the board in the power-loss campaign
found the flash or the cell still locked by the run before it: `lock_retries`, the count of such
starts, is 0 in all 1062 rows of [results/power_loss.json](../results/power_loss.json); their
cause was fixed by
[bug 012](bug-log.md#012-the-next-start-found-the-files-still-locked-by-the-run-that-had-just-ended).

All seven benches had been run on the same commit 529f1de before, with run_all on a clean tree
on 2026-11-24 from 09:58:01 to 12:14:30, every one with exit status 0, with no standby and the
guest clock exact; that run is kept as a record only (results commit 97ec30d). It started on
battery power (until 10:57:13: node_timing, bus_load, bus_off's 500 and 125 kbit/s trials and the
start of its 1 Mbit/s ones), and its host timing came out 2 to 4 times slower than in the final
runs, also after the charger came on (derived: each p50 of 97ec30d's results over the same p50
of the final results, per condition or per fault and bit rate): node_timing's sensor start
lateness 2.2 to 3.2 times, bus_off's `host_bus_off_to_driver_ms` 2.4 to 3.7 times and
`host_request_to_count_ms` 2.3 to 4.2 times; in bus_off's 1 Mbit/s trials, most of them after
the charger came on, the median bus off to driver of each fifth of each fault's trials was 100 to
183 µs, against 43 to 71 µs; and isotp_throughput's rate in 1024-byte blocks was lower by less,
4.3 % and 10.6 % (derived: one minus 97ec30d's rate over the final rate), 11,788 and 11,025
bytes/s (SocketCAN and UDP) against 12,322 and 12,339. The cause was not found (it was
not the battery alone), so all seven were run again on 2026-11-28 on AC; the comparison shows
that host timing on this laptop depends on the host's state, which is why the figures marked
host are not a property of the firmware.

A first final run, on commit 28d8f7a from 18:36:09 to 20:51:33 EST on 2026-11-23 (results
2d93e3e), was superseded because the review of phase 6 changed what some of its figures mean
and how one of them is measured (among them the parts of bus_off's figures, and the node's
restart after the ECUReset, now taken from the node's own log, with the flasher polling for the
trial 50 ms after the reset); its results stay in git history.
