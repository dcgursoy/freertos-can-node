# freertos-can-node

[![ci](https://github.com/dcgursoy/freertos-can-node/actions/workflows/ci.yml/badge.svg)](https://github.com/dcgursoy/freertos-can-node/actions/workflows/ci.yml)

A FreeRTOS telemetry node for one module of a battery pack. When finished it publishes its
measurements on CAN and takes fail-safe A/B firmware updates over the same bus. The node runs
as a Linux process on the FreeRTOS POSIX port, and its CAN controller, flash and sensors are
simulated around it, so that all of it builds, runs and is tested on a laptop and in CI.

> **Work in progress: phases 0 to 7 of 8 are done; the final runs of phases 6 and 7 are
> measured and committed.** This page is a placeholder until the last phase. The sections below
> describe only what exists today, and only the sections on phases 6 and 7 quote results, their
> headline figures; the final README will take every number from `results/*.json`.

## Where the project stands

| Phase | Content | State |
|---|---|---|
| 0 | Repository, FreeRTOS kernel, build presets, host platform layer, unit tests, sanitizers, coverage, static analysis, CI | done |
| 1 | CAN stack: CRCs, frame bit timing, controller model with fault confinement, transmit queue, SocketCAN and UDP transports, CAN tasks | done |
| 2 | Application: tasks and IPC, DBC, end-to-end protection, telemetry | done |
| 3 | Fault handling: trouble codes, the fault frame, watchdogs, reset cause | done |
| 4 | Simulated NOR flash, bootloader, A/B update logic | done |
| 5 | ISO-TP, UDS download, end-to-end update | done |
| 6 | Measurements and plots | done |
| 7 | Cortex-M3 build in QEMU with a real bootloader jump, and a UDS update over CAN onto it | done |
| 8 | Final README and documentation | |

## What phase 0 contains

- **Kernel.** [FreeRTOS-Kernel](https://github.com/FreeRTOS/FreeRTOS-Kernel) V11.3.3 as a
  pinned, unmodified submodule, built for its POSIX port with CMake. Project code is C11
  with `-Wall -Wextra -Werror` and a stricter set on top ([cmake/FcnHelpers.cmake](cmake/FcnHelpers.cmake)).
  `configASSERT`, the stack-overflow and malloc-failed hooks, run-time statistics and the
  trace facility are on ([config/posix/FreeRTOSConfig.h](config/posix/FreeRTOSConfig.h)).
- **Host platform layer** ([platform/posix](platform/posix)). On the POSIX port every task is
  a thread of a Linux process. The layer removes three systematic errors of that port:
  - its tick comes from a thread that sleeps a relative period, so FreeRTOS time runs slow
    against the wall clock. [posix_tick.c](platform/posix/posix_tick.c) locks the tick count
    to `CLOCK_MONOTONIC` at link time, without touching the kernel;
  - a thread outside the scheduler may not call the kernel, so models of peripherals reach
    tasks through lock-free rings and a simulated interrupt ([posix_irq.c](platform/posix/posix_irq.c));
  - tasks run on ordinary pthread stacks, so the kernel's stack high-water mark sees nothing.
    [posix_stack.c](platform/posix/posix_stack.c) measures the real stack instead, counted from
    the top of each task's pthread stack. The node's statistics give each task's peak
    (`stack_peak_bytes`), the part the C library and the port had in use before the task's
    code ran (`stack_start_bytes`), and the stack the task was created with, the size meant
    for the target (`stack_size_bytes`).

  **It does not turn Linux into a real-time system.** When a thread runs is still decided by
  the host's scheduler. Tick jitter, dropped ticks, wake-up times and interrupt latency in
  any result of this project are those of the host (WSL2 on the development laptop, a shared
  runner in CI) and say nothing about the same code on a microcontroller. What does carry
  over is what the host's timing does not decide: orderings, state machines, protocol content;
  the counts of a stretch of time (jobs per run, ticks dropped, jobs released early) are the
  host's.
- **Tests.** Unity unit tests for the portable code in [lib/](lib), platform self-tests that
  run small FreeRTOS programs ([tests/platform](tests/platform)), and pytest system tests that
  start the node and watch it from outside ([tests/system](tests/system)).
- **Static analysis.** clang-format, cppcheck, cppcheck's MISRA C:2012 addon on the portable
  code with [documented deviations](docs/misra-deviations.md), and clang-tidy. Every run also
  sends a file of planted defects through the same commands, so "no findings" is a checked
  statement.
- **Bug log.** [docs/bug-log.md](docs/bug-log.md) lists real bugs that a test caught. Each
  entry has a patch that re-creates the bug; CI checks that the entry's tests pass without
  the patch and fail with it.
- **First measurement.** [results/platform_timing.json](results/platform_timing.json) and
  [the plot next to it](results/platform_timing.png), written by
  [bench/platform_timing.py](bench/platform_timing.py): tick accuracy and interrupt latency
  of the host platform layer on the development laptop. Host timing, as said above.

## What phase 1 adds

The node now has a CAN path from a task to the bus and back. As a stand-in for the telemetry
of phase 2 it sends a status frame every 10 ms and answers a ping frame.
[docs/can-simulation.md](docs/can-simulation.md) describes the simulated bus in full.

- **Transports** ([platform/posix/can_backend.h](platform/posix/can_backend.h)). Linux
  SocketCAN, and a virtual bus over UDP on the loopback interface for machines without the
  `vcan` kernel module. The node and every Python tool select one with the same string
  (`socketcan:vcan0`, `udp:29500`). The UDP bus is also a python-can interface
  ([tools/fcn_tools/udpbus.py](tools/fcn_tools/udpbus.py)). A transport that fails while
  the node runs is counted and logged, and one that is gone, such as a deleted SocketCAN
  interface, stops the node with exit status 74.
- **Controller model** ([lib/can](lib/can)). A socket delivers instantly and intact; a bus
  does neither. The model puts every frame on one timeline with its exact stuffed length at
  the configured bit rate. Whenever the bus becomes free, the node's highest-priority
  mailbox and the oldest frame another node is waiting to send arbitrate, as on a real bus
  (frames of other nodes keep the order the transport delivers them in). The model applies
  the fault confinement rules of the Bosch CAN specification (error counters, error passive, bus off,
  recovery) to faults that the test bench injects as physical conditions: a shorted bus, a
  bus held dominant, a missing acknowledgement.
- **Transmit queue** ([lib/can/can_txq.h](lib/can/can_txq.h)). One latest-value slot per
  cyclic message and a bounded FIFO with a timeout for frames that must not be replaced, with
  exact accounting of every frame, and the bus-off policy: empty the mailboxes, keep
  accepting frames, ask for recovery after a hold-off that backs off. Frames that go stale in
  a mailbox during a fault that never reaches bus off are called back, so what the bus sees
  after any fault is current data.
- **CAN tasks** ([app/can_io.c](app/can_io.c)). A receive task and a transmit task behind one
  interrupt handler, connected to it by task notifications.
- **Simulation control** ([platform/posix/posix_sim.h](platform/posix/posix_sim.h)). Faults are
  applied to the simulated hardware through a channel of its own, the way a test bench works
  on a real device; the application has no hook for them.
- **Tests.** Unit tests of every module of `lib/can` and `lib/crc`, each also challenged with
  planted defects; the CRCs and frame lengths are checked against published vectors, and
  `can_bits` against an independent Python implementation on more than 100,000 frames; system
  tests that run every bus test on both transports (CI refuses to skip SocketCAN).

## What phase 2 adds

The node is now a battery-module telemetry node. It measures its module through a sensor front
end, judges and filters the readings, and publishes them on CAN in seven cyclic messages, four
of them protected end to end; a tester can switch the protected telemetry off and on with a
protected command. [docs/architecture.md](docs/architecture.md) describes the tasks and how
they work together, [docs/can-protocol.md](docs/can-protocol.md) the messages and the protection.
Phase 6's benches measure the application's timing on the host
([docs/measurements.md](docs/measurements.md)); [results/node_timing.json](results/node_timing.json)
holds the final runs' figures, and [the section on phase 6](#what-phase-6-adds) the headline ones.

- **Messages in a DBC** ([dbc/fcn.dbc](dbc/fcn.dbc)). Every frame the node sends or accepts,
  with cycle times, value tables with "signal not available" codes, and the Data IDs of the
  messages protected end to end. [tools/gen_can_db.py](tools/gen_can_db.py) generates the C
  codec in [app/gen](app/gen) from it: a struct of raw values and a pack/unpack pair per message,
  and factor and offset as exact fractions that the hand-written conversions `_Static_assert`
  on. Before generating, it refuses a DBC with overlapping signals, signals outside the DLC, a
  misplaced E2E header, or Data IDs whose CRCs collide. The generated code is checked in,
  compiled with the project's warnings and checked by the MISRA addon. CI fails when it no
  longer matches the DBC (`scripts/codegen-check.sh`; regenerate with `--update`). The codec is
  tested against cantools on random values for every message, and the generator on signals of
  every length from 1 to 32 bits.
- **End-to-end protection** ([lib/e2e](lib/e2e/e2e_p11.h)). AUTOSAR E2E Profile 11, variant
  11A, and the E2E state machine, written from the AUTOSAR specifications: BMS_PackStatus, the
  two cell-voltage messages and BMS_Temperatures carry a CRC over a Data ID that is never sent
  and a rolling counter. The published test vectors are reproduced, and the C code is compared
  with an independent Python implementation ([tools/fcn_tools/e2e.py](tools/fcn_tools/e2e.py))
  on more than 20,000 requests. Where the specification leaves a case open, the project's
  decision and its reason are in [docs/can-protocol.md](docs/can-protocol.md#end-to-end-protection).
- **Sensor front end** ([docs/sensor-model.md](docs/sensor-model.md)). The node reads its
  module through [plat_sensor.h](platform/include/plat_sensor.h). On the host, a deterministic
  model stands behind it: a 20 s load profile, cell voltages that follow the current through each
  cell's internal resistance, and seeded noise (`--sensor-seed`; the same seed gives the same
  readings, whatever the host's timing). Faults are applied through simulation control as on a
  bench (`sensor.set`, `sensor.open`, `sensor.offline`, `sensor.clear`).
- **Battery-module logic** ([lib/bms](lib/bms/bms.h)). Plausibility of every reading, a
  first-order fixed-point filter per channel with exact rounding and a proof that it cannot
  overflow, and the pack summary and state (STARTUP, NORMAL, FAULT), all in integer arithmetic.
- **The application** ([app/app.c](app/app.c), tasks in [app/app_tasks.h](app/app_tasks.h)). Five
  tasks: `can_rx` (priority 6; 7 since phase 5) for received frames and the command's
  supervision, `sensor` (5; now 6) every 10 ms, `process` (4; now 5) released by the sensor's
  samples, `can_tx` (3; now 4) below the tasks whose frames it sends, and `health` (2) every
  100 ms; phase 4 added the flash task (1), phase 5 the diagnostic task (3). The sensor task
  posts samples to a queue; the
  processing task runs lib/bms under a mutex with priority inheritance and publishes the
  protected telemetry; interrupts reach the CAN tasks by task notification. Every kernel object
  of the application is allocated statically. The conversions to the DBC's raw values are in
  one place, [app/signals.c](app/signals.c), with a compile-time check of every factor, offset
  and SNA code they rely on.
- **Commands** ([app/command.c](app/command.c)). The node checks TESTER_Command with Profile 11
  and the E2E state machine, for every frame and for every 100 ms without one, and acts on it
  only while the stream is VALID. CmdTelemetryOn switches the protected telemetry off and on.
- **A schedulability check of the real task set** ([tools/fcn_tools/sched.py](tools/fcn_tools/sched.py)).
  Response-time analysis for fixed priorities, in exact arithmetic, with priority-inheritance
  blocking, release jitter and non-preemptive sections, and the utilisation bounds only where
  their assumptions hold. The node writes its task table into its statistics and a system test checks it; the
  execution-time budgets in it are design figures for a Cortex-M3 class target and stay so:
  phase 6 runs on the host and measures the host's run time per task instead, which says
  nothing about a Cortex-M3 ([docs/architecture.md](docs/architecture.md#schedulability)).
- **Telemetry on the bus, decoded** ([tools/fcn_tools/decode.py](tools/fcn_tools/decode.py)).
  Frames decoded with cantools from the DBC and every protected one checked end to end;
  `python -m fcn_tools.monitor udp:29500` prints them live.
- **Tests.** Unit tests of every new module, each challenged with planted defects. System tests
  on both transports ([tests/system/test_telemetry.py](tests/system/test_telemetry.py)) account
  for every cyclic frame against the node's own statistics, check every protected frame with the
  independent Python implementation, compare the decoded values with the sensor model, apply
  every sensor fault through simulation control and look for it in the next frame, and send
  TESTER_Command frames with a wrong CRC, a repeated or jumping counter, another message's Data
  ID or the wrong length, which the node must count and never act on, and a stream that stops,
  which the node must not trust again until it has proved itself.

## What phase 3 adds

The node now notices when something goes wrong, keeps it as a diagnostic trouble code, tells
the bus, and resets itself when one of its tasks hangs. [docs/faults.md](docs/faults.md)
describes all of it; as in phase 2, no timing of the application has been measured for a
target (nor is any in phase 7: QEMU is not cycle-accurate).

- **Diagnostic trouble codes** ([lib/dtc](lib/dtc/dtc.h)). DTCs shaped for UDS, so that phase 5
  can serve them over ReadDTCInformation and ClearDiagnosticInformation: 24-bit DTC numbers,
  all eight bits of the ISO 14229-1 status byte with a written rule for each and every choice
  the norm leaves marked, counter-based debouncing in the style of the AUTOSAR Diagnostic Event
  Manager, the first and most recent failed and confirmed DTC, and reads by status mask. Pure
  C, no globals, the state in the caller's memory. Tested against a reference model written in
  the test from the bit definitions, on random tables and random sequences of reports.
- **The faults** ([app/fault.c](app/fault.c)). Sixteen faults in one table, each with its DTC
  number, its limits, its debouncing and a written reason for every value: cell voltage,
  temperature and current limits with hysteresis, an invalid or silent sensor front end,
  samples that stop coming, bus off and error passive (the fault confinement of phase 1 now
  feeds them), a supervised task that stopped, and a start after a reset of the watchdog, a
  failed assertion, a stack overflow or a failed allocation.
- **One owner for the DTCs.** The processing task judges every sample where the data is and
  hands the verdict to the health task through a queue; the health task alone changes the DTCs,
  so that the schedulability check of phase 2 still holds for the transmit task
  ([docs/architecture.md](docs/architecture.md#schedulability)).
- **The fault frame** BMS_Fault at identifier 0x010, protected end to end like the telemetry:
  the active and confirmed faults, the most recent one, the warning indicator and the count of
  clears, every 100 ms and in the period of every change. BMS_PackStatus says FAULT while a
  fault is active, and a tester clears the DTCs by changing CmdClearFaultsSeq.
- **Two watchdogs.** A watchdog manager in pure C ([lib/wdgm](lib/wdgm/wdgm.h)), the alive
  supervision of the AUTOSAR Watchdog Manager with its requirement numbers in the code, to
  which four tasks report; and a hardware watchdog modelled on the STM32 IWDG
  ([plat_wdg.h](platform/include/plat_wdg.h)), which the health task kicks only while the
  manager allows it. A task that stops is reported in BMS_Fault before the node is reset; a
  task that keeps the CPU is caught by the hardware watchdog alone.
- **The reset cause** ([plat_retained.h](platform/include/plat_retained.h)). What a
  microcontroller keeps in RAM across a reset is modelled by a cell with a magic, a version and
  a CRC, on the host a file the node maps (`--retained-file`); removing it is a loss of power.
  The next start reports why the last run ended, in its statistics, in BMS_NodeInfo and, after
  a reset of one of those four causes, as a DTC; a crash of the image (IMAGE_FAULT) is none
  ([docs/faults.md](docs/faults.md#the-fault-frame-bms_fault-0x010)). Its reserved words carry
  phase 4's hand-off from the bootloader to the image.
- **A hang from outside.** `sensor.hang on|spin` makes the simulated sensor front end hang, as
  a transfer that never completes would, so that the watchdog tests need no hook in the
  application (phase 8 adds two: `process.hang`, for the planted processing job,
  [faults.md](docs/faults.md#the-planted-processing-job-processhang), and `health.hold`, for a
  full queue of verdicts, [faults.md](docs/faults.md#the-held-verdicts-healthhold)).
- **Tests.** Unit tests of the new modules, each challenged with planted defects; system tests
  that apply every fault from outside and check its DTC in BMS_Fault, in BMS_PackStatus and in
  the statistics, status byte included, while the fault lasts and after it, with two
  exceptions: SAMPLE_TIMEOUT, during which no sample and so no BMS_PackStatus comes, is checked
  in BMS_PackStatus and in the statistics once the stall has ended and the node has survived
  it, and SUPERVISION_EXPIRED ends in a reset, which writes no statistics and leaves no after;
  a fault that comes and goes within one health period; the clear, ordered against the
  evidence; the watchdog reset and the next start, with and without the retained cell; and
  checks in the test harness that the node of no other system test was ever reset, and that
  in every run that ended in order every kick the health task decided on reached the hardware
  watchdog.

## What phase 4 adds

The node can now be updated without ever being left with nothing to start: two image slots in a
simulated NOR flash, a bootloader that starts a new image as a trial and rolls it back when it
does not prove itself, and metadata that survive a loss of supply in the middle of any write.
The transport is phase 5's: here a tool writes the update, with exactly the calls the UDS
download will make. [docs/update.md](docs/update.md) describes all of it; no timing has been
measured for a target.

- **A NOR flash with tearable writes** ([lib/flash](lib/flash/flash.h)). One device interface
  for the update code, with the rules of a NOR part and one made stricter: a program unit is
  written at most once between two erases, as a flash with an error-correcting code per unit
  requires. Behind it, a model that counts operations and wear, says how long each would take,
  and cuts the supply at a chosen operation with a seeded, reproducible tear: a torn program
  leaves a subset of one unit's transitions done, a torn erase a subset of the sector's bits
  set. Its limits (no weak bits, no retention errors, no read disturb, no suspend) are written
  down. On the host it runs over a file of 2 MiB and 8 KiB (`--flash-file`), each operation
  waits the typical time of a 3 V serial NOR from its datasheet, and a cut is armed on the
  command line (`--flash-cut N[:SEED]`) or at run time (`flash.cut`), as a fault of the
  simulated hardware: the run ends as a loss of supply and the next start finds what the cut
  left.
- **An image format** ([lib/image](lib/image/image.h), [lib/sha256](lib/sha256/sha256.h)). A
  256-byte header with the payload's SHA-256 (FIPS 180-4) and a CRC over the header, validated
  in steps of one 64-byte read, so that a check of a whole slot can be spread over many calls.
  A second implementation in Python ([tools/fcn_tools/image.py](tools/fcn_tools/image.py))
  is held against the C code on thousands of images. Integrity only: the documentation says
  what signatures and anti-rollback would add.
- **Boot control** ([lib/boot](lib/boot/boot.h)). Every state change of an update (adopt,
  begin, commit, attempt, confirm, rollback, reject, fallback) as a record in a log in two
  metadata sectors, with a separate commit field that holds the record's count of zero bits, so
  that every torn write is rejected with certainty, not with a probability; every operation is
  justified against the tear model step by step. A trial gets three attempts, each counted in
  the flash before it starts, so a torn attempt counts against the image and a trial that cuts
  its own supply still runs out of them. The log spreads the erases, so that the slots and not
  the metadata limit the part's endurance. A slot writer in the steps a UDS download makes,
  which erases one sector per call. Tested with a reference model of the state machine and a
  campaign that cuts every operation of every sequence at every unit position, on two flash
  models.
- **A bootloader** (`fcn_boot`, [platform/posix/boot_main.c](platform/posix/boot_main.c)). It
  reads the reset cause, selects the slot, copies the payload into a sealed memory file, checks
  its digest again, writes a hand-off into the retained cell (slot, trial or confirmed, attempt,
  version, the rollback it made) and replaces itself with the copy (`fexecve`), so the test
  harness still sees one process. On the Cortex-M3 the image runs in place, and phase 7's
  bootloader ([platform/cm3/boot_main_cm3.c](platform/cm3/boot_main_cm3.c)) checks its vector
  table, sets VTOR and the stack pointer and branches instead
  ([the section on phase 7](#what-phase-7-adds)).
- **The node's side** ([app/update.h](app/update.h)). A trial confirms itself once it has run
  5 s with the watchdog manager OK, its CAN controller error active and never bus off, and frames
  of its own acknowledged in every 100 ms period (a node alone on the bus stays error passive and
  never goes bus off, so bus off alone would not do); a new lowest-priority task makes every
  write of the node to the flash, so that its waits delay no deadline (task table, schedulability
  check and [docs/architecture.md](docs/architecture.md) updated). BMS_NodeInfo reports the
  active slot, a new message BMS_BootInfo the trial, its attempt and the confirm, and a rollback
  is the DTC UPDATE_ROLLBACK in the first BMS_Fault.
- **A flash tool** (`fcn_flash factory|stage|info`) and a reader of the flash file written from
  the documentation alone ([tools/fcn_tools/flash.py](tools/fcn_tools/flash.py)), which every
  test holds against the tool's own reading.
- **Tests.** Unit tests of every new module, each challenged with planted defects; system tests
  that start the node through the bootloader and watch it from the bus: a factory image, a trial
  that confirms itself and stays, a trial whose frames nobody acknowledges that does not confirm
  itself until they are acknowledged again, trials that crash or hang and are rolled back after
  exactly three starts, a slot with one flipped bit that is never started, an update refused while a
  trial is pending, and power cuts while an update is staged, while the bootloader counts an
  attempt or writes a rollback, and while the node confirms, each followed by a start that must
  be what the state machine says.

## What phase 5 adds

The update now comes over the bus: a tester on CAN erases the slot that does not run, downloads
the new image into it with the node running, has it checked and committed, resets the node, and
confirms the trial the bootloader starts. The node is an A/B design, so the running image
receives the download and the bootloader stays small and carries no UDS stack
([docs/diagnostics.md](docs/diagnostics.md) says why, and describes all of it; no timing has been
measured for a target).

- **ISO-TP** ([lib/isotp](lib/isotp/isotp.h)), ISO 15765-2:2016 for one connection on classical
  CAN, in pure C with the time passed in: single, first, consecutive and flow control frames,
  block size and separation time from every flow control, WAIT with a bound at both ends,
  overflow, the four timers to the microsecond, the standard's table of unexpected frames, and
  transmit confirmations that carry no identity, matched in order, with the peer's answer
  accepted as proof of a frame not yet confirmed. Every frame is padded to 8 bytes with 0xCC; a
  shorter frame is understood if it holds what its first byte says.
- **A UDS server** ([lib/uds](lib/uds/uds.h)), ISO 14229-1:2020, transport-independent: the
  default, programming and extended sessions with P2server, P2*server, responsePending and
  S3server; the general response behaviour in the standard's order, the
  suppressPosRspMsgIndicationBit, one request at a time; DiagnosticSessionControl, ECUReset,
  TesterPresent, ReadDataByIdentifier (the session, the image's version, a boot information
  record), RoutineControl (eraseMemory, checkProgrammingDependencies, and a confirm routine for
  the running trial), RequestDownload, TransferData, RequestTransferExit, ReadDTCInformation and
  ClearDiagnosticInformation, in a table of services. Long work goes through a backend that
  answers *pending*; the download's state machine maps every refusal of lib/boot's slot writer
  to its negative response.
- **The node's side** ([app/diag.c](app/diag.c), [app/diag_backend.c](app/diag_backend.c),
  [app/flash_job.c](app/flash_job.c)). A diagnostic task between the transmit task and the health
  task joins the two to the CAN tasks; its receive parameters are chosen so that the protocol
  itself bounds what its queue holds, and the response-time analysis, task table and
  [docs/architecture.md](docs/architecture.md) include it. Every flash operation is still the
  flash task's, now as one job per service step, and the flash task is supervised: a download
  stuck in it ends in a watchdog reset, never in a hang. The tester's confirm routine and the
  trial's self-confirm after 5 s of good health both exist, and the first one wins. The DTC
  services read a snapshot the health task publishes every period, and the clear is the health
  task's. The statistics count every ISO-TP result and frame, every UDS request, negative
  response and responsePending, and the download's bytes, blocks and durations.
- **A tester** ([tools/fcn_tools/diag.py](tools/fcn_tools/diag.py),
  [tools/fcn_tools/flasher.py](tools/fcn_tools/flasher.py)) on the pinned udsoncan and
  can-isotp, independent implementations of both standards, on SocketCAN or the UDP bus, with
  timeouts from the flash part's maximum times; `python -m fcn_tools.flasher` makes the
  programming sequence and writes a JSON report with the time of every step. A bench that starts
  the node again through the bootloader after a requested reset, as a board starts again.
- **Tests.** Unit tests of every new module, each challenged with planted defects; system tests
  that write ISO-TP frames by hand (a wrong sequence number, stray frames, a first frame too
  large, a tester that stops in the middle of a message, WAIT and overflow from the tester),
  send every request of every service with exactly its expected answer and compare the node's
  counters with what the tester saw, download end to end with the flasher on both transports, and
  break downloads on purpose: an image that does not validate, an image that crashes and is
  rolled back (the rollback read back through ReadDTCInformation), a download while a trial
  runs, a tester that falls silent or resets the node in the middle of one, and power cuts in
  every kind of flash operation of a download, each followed by a start through the bootloader
  that must be what the state machine says and a download that must succeed.

## What phase 6 adds

The measurements of the brief, as benches: one script per measurement in [bench/](bench), each
of which writes `results/<name>.json` (the data, with the command, the commit, the host, the load
average and the build id of every binary it ran) and `results/<name>.png`.
[docs/measurements.md](docs/measurements.md) says for each one what it measures, exactly how,
under which conditions, why its trial counts are enough, and what its figures do and do not say
about a microcontroller. The final runs of phase 6's seven benches were made on commit 529f1de,
a clean tree, one bench after the other with `python bench/run_all.py` (its `--only` and
`--from` options) on 2026-11-28, on AC power
([docs/measurements.md](docs/measurements.md#the-final-runs) has the record); target's, from
phase 7 and its update over the bus, on the committed clean tree 5694d61 on 2026-12-09. The table
at the end of this section quotes their headline figures. Every result says
which of its figures are host timing of the FreeRTOS POSIX port and which do not depend on the
host.

- **node_timing** ([bench/node_timing.py](bench/node_timing.py)). The release jitter of the
  periodic tasks against their tick's due time, the latency from a sample to the frame that
  carries it (at the end of frame and at an observer of the bus), the periods of the cyclic
  frames, the CPU load per task and the stack high-water marks, on an idle bus, under a flood at
  half the bus and during a download, on both transports. A host-only trace of the scheduler
  (`fcn_node --trace-file`, through the kernel's own trace macros; its cost per event is measured
  and stated) gives every release, start and end; an observer in a process of its own keeps every
  frame with the kernel's receive time, put on the node's clock across the steps of WSL2's wall
  clock. The sample a frame carries is found by its E2E counter and checked against the node's
  counters.
- **bus_load** ([bench/bus_load.py](bench/bus_load.py)). Every frame on the bus with its exact
  stuffed length: the load per identifier and in all, the tester's and the node's frames apart
  during a download, against the DBC's nominal load; the captured node frames must equal the
  controller's count.
- **bus_off** ([bench/bus_off.py](bench/bus_off.py)). The way into bus off, counter by counter,
  and the recovery against ISO 11898-1's 1408 bit times, at three bit rates, with every interval
  labelled as the standard's, the model's, the node's recovery policy's, the host's, or mixed (a
  sum of them, among them the node's schedule: which frames it sends when); a host-only
  trace of the controller model gives the model's time and the host's of every step.
- **isotp_throughput** ([bench/isotp_throughput.py](bench/isotp_throughput.py)). The TransferData
  rate for blocks of 1 to 1024 bytes, each block cut into the turns of both sides on one clock
  and held against the diagnostic task's budget of events per tick; the node's longest response;
  and a projection, labelled as one, of what 2048-byte blocks would save.
- **updates** ([bench/updates.py](bench/updates.py)). 50 updates over SocketCAN and 10 over UDP
  end to end with the flasher, step by step, each from the image the one before confirmed, every
  failure kept and counted; and 10 downloads of an image whose payload is 256 KiB.
- **power_loss** ([bench/power_loss.py](bench/power_loss.py)). A campaign of 1062 power cuts on
  the real programs (fcn_flash, fcn_boot and the node serving a download), every flash operation
  of a staging, a download and a trial's boot cut several times, each followed by the restart
  through the bootloader, checked against the reference state machine, and the next update;
  any trial replays from its seed.
- **platform_timing** ([bench/platform_timing.py](bench/platform_timing.py)), from phase 0, is
  run again in the final runs, now with the load check of the other benches.
- **What the node gained for it.** On the host, documented in the node's usage text,
  [docs/architecture.md](docs/architecture.md) and [docs/can-simulation.md](docs/can-simulation.md):
  its build id (`--version`, the log, the
  statistics' `build_id`), the scheduler trace (`--trace-file`) and the controller trace
  (`can.trace` on the simulation control port). Behind the existing statistics, the sum of each
  flash job kind's times (`total_ns`, for a mean): one 64-bit addition per job. The
  application's behaviour does not change; when off, the scheduler trace costs one atomic load
  per hook and the controller trace a comparison per pass of the hardware thread, and the cost
  of a record when on is measured.
- **What every bench shares** ([bench/README.md](bench/README.md)). Each builds the release
  preset and refuses to write a result whose binaries, or whose node runs, do not carry the build
  id of the tree the result names (its submodules included), or whose own script is not that
  tree's; refuses a loaded host unless told otherwise (and then marks the
  result); gives every distribution with its count and only the percentiles the count supports,
  and keeps the samples of its main figures (a histogram above 5000). The six new benches
  (node_timing, bus_load, bus_off, isotp_throughput, updates and power_loss) also redraw their
  plot from the JSON and have a `--quick` mode, a test of the bench that checks structure and
  counts only, never a time, which each one's `test_bench_<name>.py` in
  [tests/system](tests/system) runs. platform_timing has neither: its `--replot` draws from the
  raw samples it keeps under the build root, and no test runs its measurement: CI's step
  "Platform timing on this runner (reported, not gated)" runs it for the record without
  failing the job, and tests/python/test_platform_timing_cli.py tests only its command line and
  its refusals, on a stand-in self-test. `python bench/run_all.py` makes the final runs one
  bench at a time on an idle machine.
- **Tests.** Unit tests of every analysis on constructed data with known answers, a functional
  system test of each new bench (its `--quick` run; platform_timing has none, above), and tests
  of the shared runner (cleanup on every signal) and of the build-id checks.

The headline figures of the final runs. The bus runs at 500 kbit/s unless a row gives the bit
rate, and node_timing's flood takes half of it; where three figures are given they are
p50 / p99 / max.

| Measurement | Result | Kind | Source |
|---|---|---|---|
| Power cuts on the real programs, each followed by the restart through fcn_boot and the next update | 1062 trials (400 in a staging, 200 in a download, 462 in a trial's boot): 0 invariant violations, 0 cuts not where drawn, 0 failed next updates, 0 bench errors; `lock_retries` 0 in every trial (no start found the flash or the cell still locked) | count (a host stall can only add a failure); `lock_retries` host | [results/power_loss.json](results/power_loss.json) |
| Updates over the bus end to end with the flasher, image of 252,560 bytes | 50 of 50 succeeded over SocketCAN, 10 of 10 over UDP; total p50 23.3 s over SocketCAN and 23.4 s over UDP; in it, the tester's poll for the trial after the reset (`wait_for_trial`) p50 0.052 s on both; the node's own restart, from its reset to the trial's start by its log stamps (`reset_to_trial`), p50 4.72 ms and 4.57 ms | count (a host stall can only fail an update); times host | [results/updates.json](results/updates.json) |
| Download of an image whose payload is 256 KiB (262,144 bytes), SocketCAN, up to the check | 10 of 10 succeeded; total p50 24.2 s: erase 2.98 s, transfer 21.2 s, check 3 ms | count (a host stall can only fail a download); times host | [results/updates.json](results/updates.json) |
| ISO-TP/UDS TransferData, 1024-byte blocks | 12,322 bytes/s over SocketCAN, 12,339 bytes/s over UDP; block period p50 83.0 ms on both, against a floor of 79.0 ms from the node's budget of 2 events of the diagnostic task per 1 ms tick | host; floor policy | [results/isotp_throughput.json](results/isotp_throughput.json) |
| Bus-off recovery sequence at 125 / 500 / 1000 kbit/s (UDP bus, idle) | 1408 bit times (11.264 ms at 125 kbit/s, 2.816 ms at 500 kbit/s, 1.408 ms at 1000 kbit/s) in all 200 recoveries per rate, ISO 11898-1's minimum, by construction of the model on an idle bus | model | [results/bus_off.json](results/bus_off.json) |
| Hold-off before the node asks for recovery (policy: 100 ms, doubled at each further bus off up to 1600 ms, back to 100 ms after 5 s out of bus off) | 100 to 101 ms in all 600 trials (3 rates, a short and transmit errors, 100 each); a short that persists for 7 bus offs at 500 kbit/s: 101, 201, 401, 801 ms, then 1600 ms three times | policy | [results/bus_off.json](results/bus_off.json) |
| Bus load at 500 kbit/s, intermission included | idle 7.7 % (the DBC's nominal load 7.6 % typical, 8.8 % worst case); during a download 47.7 %, the tester's frames 37.2 % and the node's 10.5 %; the same on both transports to one decimal | mixed: frame lengths are protocol data, frame rates the host's | [results/bus_load.json](results/bus_load.json) |
| Sensor task (10 ms) start lateness against its tick's due time, SocketCAN | idle 54 / 230 / 979 µs; flood 40 / 266 / 997 µs; download 47 / 200 / 1618 µs | host | [results/node_timing.json](results/node_timing.json) |
| The same, UDP | idle 56 / 194 / 738 µs; flood 45 / 245 / 4188 µs; download 51 / 211 / 2227 µs | host | [results/node_timing.json](results/node_timing.json) |
| BMS_PackStatus, from the release of the sensor job that took the sample to the frame's end, SocketCAN | idle 367 / 580 / 1352 µs; flood 334 / 610 / 983 µs; download 366 / 630 / 7533 µs | host | [results/node_timing.json](results/node_timing.json) |
| The same, UDP | idle 369 / 567 / 1210 µs; flood 346 / 664 / 2542 µs; download 366 / 631 / 1066 µs | host | [results/node_timing.json](results/node_timing.json) |
| Idle task's share of the CPU (FreeRTOS run-time statistics) | SocketCAN: idle 97.1 %, flood 93.0 %, download 89.6 %; UDP: 96.9 %, 91.5 %, 89.4 % | host | [results/node_timing.json](results/node_timing.json) |
| Tick period against CLOCK_MONOTONIC, 1000 µs nominal, runs of 10 s | stock POSIX port: 1074 µs, 7.4 % long, 742 ms behind the clock after 10 s; locked tick (posix_tick.c): 1000 µs, 0.0 %, 40 µs ahead after 10 s | host | [results/platform_timing.json](results/platform_timing.json) |
| Simulated interrupt, from the raise to the task it wakes, one raise every 250 µs | signal delivery 28 / 118 / 418 µs (40,021 raises); tick-hook polling 542 / 1048 / 2125 µs (40,024 raises) | host | [results/platform_timing.json](results/platform_timing.json) |

Every figure marked host is the timing of the FreeRTOS POSIX port (for the updates and the
transfer, with a tester in Python) under WSL2's scheduler on the development laptop and is not
a microcontroller's timing. The update times, though, are set for the most part by the node's
budget of 2 events of the diagnostic task per 1 ms tick, which a target with the same tick keeps,
by the flash model's 45 ms per sector erase and, after the reset, by the tester's poll for the
trial (its first request 50 ms after the reset's answer); the host adds its scheduling and the
tester's turnaround to them. The protocol data (frame contents and lengths, an image's bytes and
blocks) and the model's bit times and figures do not depend on the host. Whether an update or a
power-cut trial succeeds can, in one direction only: a stall past the node's 500 ms watchdog or
the 1 s ISO-TP timeout fails it, and nothing the host does makes one pass, so the 0 failures and
the 50 of 50 and 10 of 10 successes stand. The ticks dropped, the jobs released early and
`lock_retries` are counts of the host's timing. The stock port's tick ran 7.4 % long in the final
run, which the locked tick the node runs on corrects, and polling has a latency of about half a
millisecond because the tick hook serves it, once per 1 ms tick. Under flood and download the
node released sensor jobs before their tick was due (over SocketCAN 1 in the flood run and 3 in
the download runs, over UDP 2 and 3; at most 915 µs early) and one health job (UDP download,
746 µs early), none more than a tick and none on an idle bus, and those jobs stay in the
distributions. The maxima of the start lateness and the BMS_PackStatus latency are 0.738 to
1.35 ms on an idle bus and 0.983 to 7.53 ms under flood and download, against a p99 of at most
664 µs in every condition. No node_timing run dropped a tick (`tick_dropped` 0 in every run on both
transports), so no job was measured on a tick grid that posix_tick.c had moved after a drop
(`release.<task>.after_drop` is empty), and the largest maxima, 7.53 ms of BMS_PackStatus in
the SocketCAN downloads and 4.19 ms of start lateness in the UDP flood, came without a drop. In the
periods, BMS_Heartbeat (10 ms) had one interval 9.74 ms too long in the SocketCAN downloads and
none more than 4.25 ms too long in any other condition (UDP flood)
([docs/measurements.md](docs/measurements.md)). The health task's own use of its host stack
reaches 4712 bytes (SocketCAN flood, UDP flood), more than the 4096 bytes it was created with,
and 4648 bytes in the SocketCAN downloads and on the idle UDP bus; the idle task's is 2072 bytes
against its 2048 in every condition, because host threads have x86-64 frames; that is no
overflow of the target's stacks. Phase 7 measures those on the Cortex-M3 in QEMU: the deepest
points seen in its workloads W1 to W5, an update over the bus and a bus off in a trial among
them, are 1,012 of the health task's 2,044 usable bytes and 196 of the idle task's 1,020, and
the smallest margin of any task is the flash task's 620 bytes, after the download, check and
commit of an update ([results/target.json](results/target.json) `stacks`; every task in
[the section on phase 7](#what-phase-7-adds)).

## What phase 7 adds

The node and its bootloader now also run on a real Cortex-M3: the Arm MPS2 board with the AN385
image as QEMU 8.2.2 models it (`mps2-an385`), on FreeRTOS's GCC/ARM_CM3 port, built with
arm-none-eabi-gcc 13.2.1 and newlib-nano at -Os (the `cm3` preset,
[cmake/toolchain-arm-none-eabi.cmake](cmake/toolchain-arm-none-eabi.cmake)). app/ and lib/ are the
host build's code; phase 7 added only lib/bootimg's entry checks to them, pure code that both
builds test. What belongs to the board is in [platform/cm3](platform/cm3), what both platforms
share in [platform/common](platform/common) and [config/common](config/common/FreeRTOSConfig_app.h).
[docs/target.md](docs/target.md) describes all of it, and what QEMU cannot show. QEMU is not
cycle-accurate and runs here without -icount, as fast as the host lets it, so no time measured
under it is a figure of the node: the target's results are bytes, counts and boot facts, and the
node's times stay those of phase 6.

A UDS update over ISO-TP onto the Cortex-M3 (QEMU) runs through the same flasher as the host,
and the trial's confirm is shown to wait under an unacknowledged bus and after an injected bus
off ([tests/target/test_update_cm3.py](tests/target/test_update_cm3.py)).

- **The memory map** ([platform/cm3/ld/memory.ld](platform/cm3/ld/memory.ld)). QEMU models every
  memory of the AN385 as RAM: there is no flash part, no CAN controller (lib/can's model stands
  in for it, below) and no reset-cause register. Of the product, only the bootloader is loaded
  into QEMU, at 0x0, and QEMU writes it back at every reset, so no write can change it, which
  stands for a write-protected boot sector. The flash is lib/flash's NOR model, with the host's
  layout, over the 16 MiB PSRAM at 0x21000000, which the harness backs with a file that keeps it
  across resets, QEMU runs and a kill. The retained cell has one address in every program,
  0x2001FF00, asserted at link time.
- **A bootloader with a real jump** (`fcn_boot_cm3`,
  [platform/cm3/boot_main_cm3.c](platform/cm3/boot_main_cm3.c)). The host's steps and log lines
  on the same lib/boot, behind a validator that adds a check of the slot's vector table to
  lib/bootimg's ([lib/bootimg/bootimg_entry.h](lib/bootimg/bootimg_entry.h)), so that select never
  chooses an image that cannot start from its slot. Before the jump it reads the header back,
  recomputes the image id and compares it with the one select validated, and checks the vector
  table again; the payload's digest is not computed a second time, because a write guard lets
  nothing but the metadata be written after the validation, and the jump is refused if the guard
  refused anything. Then the switch ([platform/cm3/cm3_jump.c](platform/cm3/cm3_jump.c)):
  interrupts masked, the peripherals and the NVIC back as a reset leaves them, the watchdog armed
  for the image's start, VTOR set to the image's table, and in one asm block the main stack
  pointer loaded, interrupts enabled and a branch to the image's reset handler; the image starts
  with PRIMASK 0 and CONTROL 0. Every check has a test that fails without it
  ([docs/target.md](docs/target.md#every-check-and-the-test-that-fails-without-it)).
- **Images that execute in place, one per slot.** The node is linked twice, for slot A (its
  vector table at 0x21002100) and for slot B (0x21102100); `fcn_tools.image pack --target
  mps2-an385` packs the raw payload, and `fcn_flash factory|stage --target mps2-an385` writes it
  into the flash file and refuses an image linked for the other slot. The bootloader refuses one
  at select (a trial is rejected without an attempt used; a confirmed image is treated as one
  that does not validate, so the previous image starts if it validates). The
  node's own slot writer still accepts such an image, a documented limit
  ([docs/update.md](docs/update.md#the-slot-writer)).
- **A/B updates across real resets.** A factory image adopted; a trial that confirms itself and
  starts as the confirmed image after a power-off; trials that fault, hang or reset themselves,
  each rolled back after exactly three starts; through SYSRESETREQ and the watchdog's reset,
  which in QEMU keep the RAM, so every start reads the cell the one before left.
- **Reset causes from the cell alone** ([platform/cm3/cm3_reset.h](platform/cm3/cm3_reset.h)). A
  software reset writes its reason, the fault handlers write IMAGE_FAULT, and the watchdog's first
  expiry raises the NMI, whose handler writes WATCHDOG and seals the cell first. If that handler
  fails before it has written the reason, the second expiry resets with nothing written and the
  next start reads POWER_ON, a known limit that a scenario tests
  ([docs/faults.md](docs/faults.md)); one that fails after the write leaves WATCHDOG in the cell.
- **The node on the Cortex-M3** ([platform/cm3/node_main_cm3.c](platform/cm3/node_main_cm3.c)),
  in the host's start order, with all its tasks, a 32-bit tick that wraps 20 s after every start,
  and the log through a ring that UART0's interrupt drains. Its CAN controller is lib/can's
  model, run in the guest's interrupts ([platform/cm3/cm3_can.h](platform/cm3/cm3_can.h)), which
  paces the node's frames at 500 kbit/s and acknowledges them; every frame the model completes
  goes to UART1 as one packet, so that the DBC decoder and its E2E check judge the telemetry
  offline ([tools/fcn_tools/canmirror.py](tools/fcn_tools/canmirror.py)). UART1 also receives:
  through a bridge to a UDP bus of the host, the bus's frames go through the model, and
  reception, ISO-TP and UDS run on the target
  ([tests/target/test_link_cm3.py](tests/target/test_link_cm3.py)), and so does an update over
  the bus through the host's flasher (with `--slow-link`, since the link is slower than the bus,
  and `--slot-a/--slot-b`, so that it sends the image linked for the slot the node will write),
  from the download to node B confirmed, and the refusal at the check routine of an image that
  does not validate, the node staying on slot A
  ([tests/target/test_update_cm3.py](tests/target/test_update_cm3.py)). The confirm's CAN
  conditions hold there as the model's verdict on a bus no other node disturbs, since the model
  gives the acknowledgement as no peer on a UDP bus can. They are evaluated, not constant: on a
  bus where nobody acknowledges, the trial goes error passive and its confirm waits until the bus
  hears it again, and when 32 destroyed transmissions take the trial bus off, it recovers and
  confirms by its own window, a whole window after the period of the bus off. The host's bus
  faults run against the node through the bridge too
  ([tests/target/test_bus_cm3.py](tests/target/test_bus_cm3.py)).
- **The target's own stack marks** ([bench/target.py](bench/target.py),
  [results/target.json](results/target.json) and [its plot](results/target.png)), by two
  methods: the kernel's high-water mark of each task, which the node sends in BMS_TaskStats
  (method A), and the host's scan of the 0xA5 paint in a copy of each stack taken from the stopped
  guest over QMP (method B); also the main stack, on which the controller model's passes run,
  with GCC's count of the model's own frames on it, the bootloader's stack, the use of each
  memory region and the sizes.
  [docs/measurements.md](docs/measurements.md#target-the-node-and-its-bootloader-on-the-cortex-m3-qemu)
  says how.
- **Tests** ([scripts/test-target.sh](scripts/test-target.sh), CI's `target` job). lib/'s unit
  tests compiled for the Cortex-M3 and run in QEMU, with planted defects (a division by zero, a bus
  fault, a stack overflow, a hang) that the runner must report with their function and file:line;
  the link contract of every ELF and payload; boot scenarios with test payloads and two
  fault-injection bootloaders; a FreeRTOS self-test (time across a wrap, a critical section
  against an interrupt, the log ring, a known frame seen by the high-water mark, every fatal
  path's reason read by the next start); the CAN controller's contract, on the model; the link,
  the bus faults and the update over the bus through the bridge (above); and the node scenarios,
  in which node A runs 40 s of guest time across the tick wrap with its mirror decoded, its
  stacks read by both methods and its build id the ELF's; and a `--quick` run of
  bench/target.py (tests/target/test_bench_target.py). Static analysis covers the cm3 build too,
  and [bug 013](docs/bug-log.md#013-a-test-read-a-window-of-one-byte-enums-as-an-array-of-int)
  is the target's.

The headline figures of the target, from [results/target.json](results/target.json), made by
`python bench/target.py` from the committed clean tree 5694d61 on the development laptop: five
workloads of 5 runs each, every run on a new flash file. *W1* is node A in lib/boot's factory
state, adopted and run 60 s of guest time across the tick wrap; *W2* node B staged behind node A,
its trial confirmed, then started as the confirmed image after a second power-on; *W3* the payload
that faults, staged behind node A, rolled back after its three attempts, with node A running on.
In these three the node is alone on its modelled bus and receives nothing. *W4* is an update over
the bus through the bridge: the flasher downloads node B 2.0.0 into node A's slot B, and node A
checks and commits it (*W4/A*, measured before the reset); after the ECUReset, which the bench
sends as a tester, the trial answers its UDS reads and the confirm routine (31 01 F0 00) confirms
it (*W4/B*). *W5* is node B's trial on the bus through the bridge, taken bus off from its first
frames (`can.inject tx 32`), recovered and confirmed by its own window. W4 runs the deep paths of
can_rx, diag and flash, and W5 those of a bus off and its recovery, so no task is marked as not
exercised (`not_exercised`). A peak is the deepest point these 30 measurements
(W4's runs are measured twice) reached, not a bound, and the margin is the usable stack less the
peak less 64 bytes for an exception frame that may not have landed at the deepest point.

| Measurement | Result | Kind | Source |
|---|---|---|---|
| Task stacks: peak (methods A and B) of the usable bytes, and margin | can_rx 260 of 2,044, margin 1,720; sensor 292 of 2,044, 1,688; process 516 of 2,044, 1,464; can_tx 740 of 2,044, 1,240; health 1,012 of 2,044, 968; flash 1,364 of 2,048, 620; diag 556 of 2,048, 1,428; IDLE 196 of 1,020, 760 | bytes, deepest seen under W1 to W5 | `stacks.<task>.configured_bytes`, `.max_peak_bytes`, `.margin_bytes`, `.covered_by` |
| Where the bus made a peak deeper | can_tx 740 in W5's bus off and recovery (292 in the others); diag 500 in W4/A and 556 in W4/B (at most 276 in the others); process 516 in W4/A (476 in the others); health 980 in W4/A, and 1,012 by method B in one W4/B run (948 in the others); can_rx 260 in every workload | bytes | `stacks.<task>.peak_a_bytes.by_workload`, `stacks.<task>.peak_b_bytes.by_workload` |
| Smallest task margin | the flash task's 620 bytes, from its peak of 1,364 in W4/A, after the download, check and commit, and in W4/B (1,340 in W2 and W5, where the trial confirms itself; 1,020 in W1 and W3); no margin below 0 | bytes | `summary.smallest_task_margin`, `stacks.flash.peak_a_bytes.by_workload`, `margins_below_zero` |
| Method B less method A | 0 bytes for every task in 29 of the 30 measurements, and 64 bytes for the health task in W4/B's run 5 (948 by method A, 1,012 by method B); the 5 runs of a workload differ by at most 64 bytes (diag in W4/B), and not at all for can_rx, sensor, can_tx, flash and IDLE | bytes | `summary.method_b_minus_a_min`, `summary.method_b_minus_a_max`, `stacks.<task>.b_minus_a_bytes`, `stacks.<task>.peak_a_bytes.by_workload.<W>.spread` |
| The node's main stack, 4,096 bytes | main() before the scheduler 936 (840 in 29 of the 30 measurements, 936 in W5's run 5), the handlers 744 in W4/A (600 at most in W1 to W3; 224 in phase 7's runs before the controller model), margin 3,096; GCC's count of the model's own static frames on a handler's path, not a measurement, is at most 648 bytes, on UART1's receive handler | bytes | `msp.size_bytes`, `summary.msp_main_before_scheduler_peak`, `summary.msp_handler_peak`, `msp.by_workload`, `msp.pre_m8_handler_peak`, `msp.model_static_chain_bytes`, `summary.msp_margin` |
| The bootloader's stack, 8,192 bytes | peak 1,376 for a factory adopt and a rollback, 1,212 for a trial and a confirmed start | bytes | `bootloader.stack_bytes`, `summary.bootloader_peak` |
| Memory use | BOOT 22,788 of 65,536 bytes (34.8 %); RAM 11,384 of 130,816 for the bootloader (8.7 %) and 88,032 for each node image (67.3 %), main stack included; a slot's payload 72,032 of 1,048,320 (6.9 %) | bytes | `regions.boot`, `regions.ram.<program>`, `regions.slot.<program>` |
| Counters | log lines dropped 0; frames the CAN driver refused for want of a free mailbox, and packets dropped on the way to UART1, 0 in every run; frames aborted 0 in W1 to W4 and 3 to 6 in each W5 run, where the transmit queue aborts what its mailboxes hold around the bus off; failed transmit attempts 32 in each W5 run and 0 in the others; heap_4's heap never set up (no figure for it) | count | `summary.log_dropped_lines`, `counters.can`, `summary.heap_set_up_in_runs` |
| The update over the bus (W4) | in every run the flasher committed node B 2.0.0, an image of 72,288 bytes in 71 blocks of 1,024, every block answered and the check step ok, and the trial ended CONFIRMED by the confirm routine (`confirmed_by`), which the bench sent as a tester; node A's start received all 10,389 frames the bridge took from the bus for it, and the trial's start all 8 | functional facts; counts | `w4.runs[].flasher`, `.trial`, `.reception` |
| The bus off in a trial (W5) | in every run the 32 injected errors were carried out, the controller went bus off once and came back error active with TEC and REC 0, and the update monitor counted 1 period with a bus off and asked for the confirm in period 51, a window being 50 periods | functional facts; counts | `w5.runs[].injection`, `.can`, `.monitor` |
| Boot records | every W1 run adopted node A (VTOR at entry 0x21002100); every W2 run started node B as a trial, attempt 1, at 0x21102100, and then as the confirmed image; every W3 run started the faulting payload for attempts 1 to 3, then node A with the hand-off ROLLBACK; every W4 run started node A as the confirmed image, then, with the reset cause REQUESTED, node B 2.0.0 as a trial, attempt 1, at 0x21102100; every W5 run started node B as a trial, attempt 1; one run repeated, W5's run 4, after a start with the reset cause WATCHDOG | functional facts | `boot_records`, `repeated` |
| QEMU's speed on the development laptop, a loop of 40,000,000 instructions against timer 0 | median 1,472.5 guest instructions per µs (1,155.4 to 2,114.9 over 25 loops), 58.9 times what a 25 MHz Cortex-M3 retires at most | QEMU, not the node | `summary.qemu.guest_instructions_per_virtual_us`, `qemu.instructions_per_virtual_us`, `qemu.times_a_25_mhz_m3_at_most` |

The last row is the measured reason why no time of the node on QEMU is a figure: timer 0 follows
the host's clock, and the guest runs as fast as the host lets it. -icount does not help: with
sleep=off SysTick ran at half the rate of timer 0 when it was tried, so the FreeRTOS tick and the
platform's clock would disagree by a factor of two, and with sleep=on virtual time is real time
again ([tools/fcn_tools/qemu.py](tools/fcn_tools/qemu.py); that finding has no figure in the
results). Nor is the bus's timing on the target a figure: it is the model's, in QEMU's real time,
and bus load and flood are not run on the target (`limits`). The stack marks hold for the code that
ran, which W4 and W5 extend to a download, a trial's UDS reads and confirm, and a bus off and its
recovery. The model gives the acknowledgement, as no peer on a UDP bus can, so the confirms of W2
and W4/B hold as the model's verdict on a bus nobody disturbs, and W5's shows the bus-off
condition evaluated (`not_exercised`). QEMU's guest clock runs on while its CPU thread is held
up, so a stall of the host can expire a watchdog with nothing wrong in the guest: node A's 40 s
run and the runs on the bus in the tests are repeated once, with a warning, when a start after
the watchdog's reset is their only fault, and a run that updates the node with the flasher (the
update, the bad image, bench W4) also when its failed step shows a stall of the host (a timeout,
an unexpected response or a failed blocking send while the guest's bytes paused and resumed,
[docs/target.md](docs/target.md#how-the-target-tests-run)); the bench repeats such a run once
and records it; one final run needed it, W5's run 4, and its repetition passed (`repeated`).
The fault and NMI paths flush the log but print no stack report, a deviation from the phase 7
plan recorded in [docs/target.md](docs/target.md#deviations-from-the-phase-7-plan), which lists
the others.

## Build and test

Ubuntu 24.04 (natively, or under WSL2):

```bash
sudo apt-get install build-essential cmake ninja-build python3-venv can-utils cppcheck clang-tidy clang-format
```

```bash
git clone --recurse-submodules https://github.com/dcgursoy/freertos-can-node.git
```

```bash
cd freertos-can-node && scripts/setup-python.sh
```

```bash
scripts/check.sh
```

`scripts/check.sh` runs the checks CI runs: that the code generated from the DBC is current,
static analysis, the debug and release builds, the unit and platform tests under
AddressSanitizer and UndefinedBehaviorSanitizer, the tests of code shared between threads
under ThreadSanitizer (the lock-free ring, the watchdog manager's alive counters, the CAN
driver against the controller's hardware thread, the sensor model read by one thread while
another serves its simulation control commands, and the host's flash, operated by one thread
while another serves `flash.status` and `flash.cut`), coverage of `lib/` and `platform/common/`,
the system tests and the verification of the bug log, and the Cortex-M3 target's steps: its
static analysis, its build, its tests in QEMU and its bug-log entries. The
individual steps are `scripts/codegen-check.sh`, `scripts/static-analysis.sh` (with
`--target cm3` for the target), `scripts/build.sh`, `scripts/test-unit.sh`,
`scripts/test-tsan.sh`, `scripts/coverage.sh`, `scripts/test-target.sh`,
`scripts/test-system.sh` and `scripts/buglog-verify.sh` (with `--target`). The target's steps
need `gcc-arm-none-eabi libnewlib-arm-none-eabi qemu-system-arm`; without them they say so and
pass, unless `FCN_REQUIRE_TARGET=1`, which CI's `target` job sets
([docs/target.md](docs/target.md#how-the-target-tests-run)). A test whose verdict depends on the
host keeping time reports a missed timing tolerance on its own, apart from every other failure:
a C self-test exits with status 75, a Python test raises `TimingToleranceMissed`
([tools/fcn_tools/timing.py](tools/fcn_tools/timing.py)). Such a test, and nothing else, is
repeated once. If it misses its tolerance again, `scripts/test-system.sh` exits with status 75
instead of 1, the status the C self-tests use for a missed timing tolerance: either the host
did not keep time or the timing has regressed, and a repetition on an otherwise idle machine
tells them apart. `scripts/buglog-verify.sh` follows the same rule: an entry whose test
missed only timing tolerances twice, with or without the bug, is reported as inconclusive,
and the script exits with 75 if nothing else failed. `scripts/check.sh` does not stop at such a
75: it runs the steps after it, the bug log's verification among them, so that a timing miss
cannot hide a regression they would catch, and exits with 75 at the end if no step failed
outright (a step that does fails it with that step's status). CI's check job does the same: its
step passes after a 75 and records it, the later steps run, and the job's last step fails the
job with 75 and names the steps that missed timing tolerances. In the target job the bug log's
run is the last check, so a 75 there fails the job without leaving a check unrun.
The protocol's own timers are not timing tolerances, except in a test marked `timing` that
judges such a time itself: the system tests on the diagnostic connection need the host to keep
to them (N_Bs, N_Cr, S3server), as any tester must, and a test that fails because the host
missed one fails outright, without a repetition
([docs/diagnostics.md](docs/diagnostics.md#the-protocols-own-timers-in-the-system-tests)).
`scripts/test-system.sh` tests the
`fcn_tools` of the checkout it runs in:
it puts that `tools/` directory on `PYTHONPATH` and stops if Python imports the package from
anywhere else, such as another checkout that the virtual environment's editable install
points to. The ThreadSanitizer runtime of gcc 13 needs address-space
randomisation off on kernels that randomise mmap with more than 28 bits (WSL2 among them);
`scripts/test-tsan.sh` turns it off for the test run with `setarch -R`. CI adds the steps that
belong to the runner: it checks the executable bits in the git index, creates and verifies the
SocketCAN interface `vcan0`, and runs the timing benchmark for the record.

The benches of phase 6 are not part of `scripts/check.sh`: a measurement needs an idle machine
and, for a result to quote, a committed tree. [bench/README.md](bench/README.md) has their
commands and `python bench/run_all.py` makes all of them; the system tests run the `--quick`
mode of each but platform_timing, which has none, and a quick run checks the bench, not the
figures.

## Repository layout

```
lib/             portable C11 modules: no OS calls, no malloc; covered by the unit tests
app/             the FreeRTOS application: tasks and their IPC (app.c), the conversions to the
                 DBC (signals.c), the frames (telemetry.c), the command receiver (command.c),
                 the faults and their DTCs (fault.c), the node's side of an update (update.c),
                 the diagnostic connection and its backend (diag.c, diag_backend.c), the flash
                 jobs of a download (flash_job.c); gen/ is generated from the DBC by
                 tools/gen_can_db.py
dbc/             the CAN messages (fcn.dbc), the source of app/gen/ and of the Python decoders
platform/        include/ is what the application expects from a platform;
                 posix/ implements it on Linux under the FreeRTOS POSIX port, and holds the
                 host's bootloader (fcn_boot) and flash tool (fcn_flash); cm3/ implements it
                 on QEMU's Cortex-M3 (mps2-an385), with that target's bootloader
                 (fcn_boot_cm3), node images and linker scripts; common/ is the pure code
                 both share
config/          FreeRTOSConfig.h per platform (posix/, cm3/) over the shared common/;
                 MISRA suppressions
cmake/           the compiler settings every project target gets; the cross toolchain
tests/           unit/ (Unity), platform/ (tests of the host layer), python/ (pytest, tools),
                 system/ (pytest, the node as a process), tools/ (C helpers the tests call),
                 headers/ (each header compiled alone), cm3/ (the runtime of the unit tests
                 in QEMU, the board layer's tests, the test payloads), target/ (pytest, the
                 Cortex-M3 build in QEMU)
tools/           Python package: node and bus control, UDP bus for python-can, decoding and
                 E2E checks, the schedulability check, the image format and the flash file,
                 the UDS tester and the flasher, result files and what the benches share
                 (the runner, the bus observer, the analyses), QEMU, the UART1 link's codec
                 and the bridge that puts the target on a CAN bus; the codec generator;
                 cm3_run.py, the runner of the target's unit tests
bench/           the benches (one script per measurement, bench/README.md) and run_all.py, the
                 final runs; they write results/
results/         measured data (JSON with provenance and the build ids) and plots of the final
                 runs; no microcontroller timing
scripts/         one script per build, test and analysis step
docs/            the application, the CAN protocol, the simulated CAN bus, the sensor model,
                 fault handling, the update, diagnostics (ISO-TP and UDS), the Cortex-M3
                 target in QEMU (docs/target.md), the measurements, bug log, MISRA
                 deviations, notes on WSL
third_party/     FreeRTOS-Kernel and Unity, pinned submodules
```

## Windows and WSL2

The project is developed on Windows with WSL2. Two things are worth knowing there:

- Keep build trees and the Python environment on the Linux filesystem, not on the Windows
  drive: set `FCN_BUILD_ROOT` and `FCN_VENV` (for example to `~/fcn-build` and `~/.venvs/fcn`)
  before running the scripts.
- The stock WSL2 kernel has no `vcan` module. Everything runs on the UDP bus without it, and
  the SocketCAN half of the tests is skipped; [docs/wsl-vcan.md](docs/wsl-vcan.md) shows how
  to add the module and run that half too.

## Licence

MIT, see [LICENSE](LICENSE). FreeRTOS-Kernel and Unity are MIT-licensed as well.
