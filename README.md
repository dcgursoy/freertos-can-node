# freertos-can-node: a battery-module CAN node with fail-safe A/B firmware updates, on FreeRTOS

[![ci](https://github.com/dcgursoy/freertos-can-node/actions/workflows/ci.yml/badge.svg)](https://github.com/dcgursoy/freertos-can-node/actions/workflows/ci.yml)

Firmware in C11 for one module of a battery pack. It samples cell voltages, temperatures and
current, publishes them on CAN, detects faults, and takes firmware updates over the same bus.
**If the supply fails during an update, the node still has an image it can start. If a new image
does not prove itself healthy, the old one comes back.**

There is no physical board. The same application runs as a Linux process and on a Cortex-M3 in
QEMU, where a bootloader jumps into one of two image slots. The CAN controller, the flash and the
sensors are software models, so everything here builds, runs and is tested on a laptop and in CI.
[Try it](#try-it) starts the node, updates it over the bus and cuts the power during an update.

## Highlights

| | |
|---|---|
| **Power-loss safety** | **1,062** supply cuts inside the flash operations of an update: after every one the flash read as the state before or after the cut operation, and the board started again and took the next update (Linux build, simulated NOR flash) |
| **Firmware update** | UDS (the automotive diagnostic protocol) over ISO-TP (its transport on CAN), into the slot that is not running: **60 of 60** updates of the Linux build succeeded, 252,560 bytes in 23.3 s (median of the 50 over SocketCAN) at a modelled 500 kbit/s; 5 of 5 of the Cortex-M3 build (72,288 bytes) in QEMU |
| **Rollback** | a new image runs on trial: a tester or 5 s of good health confirms it, or it is rolled back after three starts |
| **CAN** | 14 messages in one DBC file (the CAN database), 6 with a CRC and a counter after AUTOSAR's end-to-end (E2E) Profile 11; 7.7 % bus load at 500 kbit/s; error counters, bus off and recovery by the Bosch CAN 2.0 rules, in a controller model |
| **Fault handling** | 17 diagnostic trouble codes (DTCs), readable over UDS; the `health` task supervises the other six, and a hardware watchdog (simulated) covers `health`; a reset cause that survives the reset |
| **Footprint** (Cortex-M3) | bootloader 22,788 bytes; node 72,032 bytes of image and 88,032 bytes of RAM, controller model included; deepest task stack seen: 1,364 of 2,048 bytes |
| **Verification** | over 900 C unit test cases, with a coverage gate; address, undefined-behaviour and thread sanitizers; system tests on two bus transports; tests on the Cortex-M3 in QEMU; CI puts every logged bug back to prove that its test still catches it |

## How the parts fit

```
  tester (Python): live monitor, UDS flasher
      ▲
      │ virtual CAN bus, modelled at 500 kbit/s
      ▼
 ┌─ simulated hardware ─────────────────────────────────────────────────────┐
 │ CAN controller              sensor front end          hardware watchdog  │
 └────┬─────────▲──────────────────────┬───────────────────────▲────────────┘
      │         │                      │                       │ kick
 ┌─ the node: seven FreeRTOS tasks (number = priority) ────────┼────────────┐
 │    ▼         │                      ▼                       │            │
 │ can_rx 7  can_tx 4 ◄─ telemetry ─ sensor 6 ─► process 5 ─► health 2      │
 │    │         ▲                    10 ms       filter,      100 ms: DTCs, │
 │    │ UDS     │ UDS                            limits       alive check   │
 │    ▼         │                                                │          │
 │  diag 3: ISO-TP, UDS ─── erase, write, check ──► flash 1 ◄────┘ confirm  │
 └─────────────────────────────────────────────────────┬────────────────────┘
                              update log and idle slot ▼
 ┌─ simulated NOR flash ────────────────────────────────────────────────────┐
 │ update log (2 sectors)  │  slot A: image, 1 MiB  │ slot B: image, 1 MiB  │
 └─────────▲────────────────────────────┬───────────────────────────────────┘
           │ trial attempts, rollback   │ the chosen image, SHA-256 checked
           │                            ▼
         bootloader: picks the slot, then starts the node from it
```

The telemetry arrow stands for the frames of `sensor`, `process` and `health`.
[docs/architecture.md](docs/architecture.md) lists every connection between the tasks, with its
mechanism and the reason for it. Both builds compile the same [app/](app) and [lib/](lib) sources:

| | Linux process | Cortex-M3 (QEMU `mps2-an385`) |
|---|---|---|
| FreeRTOS V11.3.3 port, kernel unmodified | POSIX | GCC/ARM_CM3 |
| Start of an image | the bootloader copies the image, checks the copy and replaces itself with it (`fexecve`) | in place: VTOR, main stack pointer, branch |
| CAN bus | SocketCAN (`vcan0`) or UDP on the loopback interface | UART1, bridged to the UDP bus |
| Flash model on | a file | the board's PSRAM, backed by a file |
| Used to measure | update success, power cuts, bus behaviour, host timing | stack depth, memory use, boot and update on the target |

## Why a power cut during an update is safe

Two slots hold images, and exactly one slot is *confirmed*. An update writes only the other one.
Four rules in [lib/boot](lib/boot/boot.h) do the rest:

1. **A state change is one new record in a log.** The record is programmed first, then its commit
   field. Until the commit field is complete, the previous record is the state.
2. **A torn record never looks complete.** The design assumes that an interrupted program leaves
   some bits at 1 that should have become 0, and that an interrupted erase turns some of the old 0
   bits into 1. Compared with the complete record, either can only leave too many 1s. The commit
   field holds the number of 0 bits in the record. Such damage can only lower the real number and
   only raise the stored one, so the two no longer match (a Berger code). A CRC-32 guards against
   other damage.
3. **A slot being written is never started.** It becomes a *trial* only after its SHA-256 has been
   checked and a commit record written.
4. **A trial starts at most three times.** Each start is counted in flash *before* it happens, so an
   image that crashes, hangs or brings down its own supply still runs out of attempts. Then the
   bootloader returns to the confirmed image.

[docs/update.md](docs/update.md#boot-control) has the record format, the state machine, and what a
cut in each step leaves behind.

## Design decisions

| Decision | Why | What it costs |
|---|---|---|
| The running image receives the update. The bootloader has no CAN and no UDS. | The old image keeps working during the download and stays as the fallback. The bootloader stays small. | A second slot of flash. |
| A trial confirms itself only after 50 healthy 100 ms periods in a row: tasks alive, controller error active, at least one frame acknowledged. | An image that runs but is not heard on the bus must not become permanent. | It proves that the node can send, not that it can receive. A confirm by the tester proves both. |
| Each cyclic message has one transmit slot that keeps only the newest value. | After a busy spell or a bus off, the bus gets current values and no backlog. | Older values are dropped. They are counted. |
| After bus off the node waits 100 ms, then twice as long for each further bus off, up to 1.6 s. | A fault that is still there takes the node straight back to bus off. | At least 100 ms off the bus, even after a short fault. |
| The flash task has the lowest priority, and it is supervised. | A sector erase takes 45 ms on the modelled part and must delay nobody. A flash call that never returns must end in a reset. | Flash work waits for all other work. |
| The diagnostic task handles at most two events per 1 ms tick. | It bounds the CPU time that a tester can take from the tasks below. | Download speed: this limit is the bottleneck, not the bus. |

## What is actually running

1. **Application** ([app/](app)): seven statically allocated tasks. Every 10 ms a sample goes
   through plausibility checks and fixed-point filters ([lib/bms](lib/bms)) and out as protected
   telemetry. A response-time analysis checks the task set against its deadlines, with assumed
   execution times. [docs/architecture.md](docs/architecture.md)
2. **CAN** ([lib/can](lib/can), [dbc/fcn.dbc](dbc/fcn.dbc)): a transmit queue with bus-off
   handling, and a controller model that gives every frame its exact stuffed length, arbitrates,
   and keeps the error counters. The C codec is generated from the DBC. CRC, counter and data ID
   follow AUTOSAR E2E Profile 11 ([lib/e2e](lib/e2e)).
   [docs/can-protocol.md](docs/can-protocol.md), [docs/can-simulation.md](docs/can-simulation.md)
3. **Faults** ([lib/dtc](lib/dtc), [lib/wdgm](lib/wdgm)): trouble codes with debouncing and the
   ISO 14229-1 status byte, and alive supervision in the style of the AUTOSAR Watchdog Manager. If
   a task stops, the node reports it on the bus, stops feeding the watchdog and is reset. The next
   start reports why the last one ended. [docs/faults.md](docs/faults.md)
4. **Diagnostics** ([lib/isotp](lib/isotp), [lib/uds](lib/uds)): ISO 15765-2 transport and a UDS
   server with sessions, trouble codes, routines, download and reset.
   [docs/diagnostics.md](docs/diagnostics.md)
5. **Update and boot** ([lib/boot](lib/boot), [lib/image](lib/image), [lib/flash](lib/flash)): the
   update log, the image format, and a NOR flash model that can be cut in any program or erase,
   with a reproducible tear. [docs/update.md](docs/update.md)
6. **Linux platform** ([platform/posix](platform/posix)): the controller model runs in a thread
   outside the scheduler and raises simulated interrupts. A reset ends the process. Faults of the
   bus, the [sensors](docs/sensor-model.md) and the supply are injected into the simulated hardware
   from outside.
7. **Cortex-M3 platform** ([platform/cm3](platform/cm3)): start-up code, linker scripts, fault
   handlers, and a bootloader that checks an image's vector table before it jumps. Images run in
   place, so each release is linked once per slot. [docs/target.md](docs/target.md)

## Results

Every figure in this section's tables comes from a JSON file in [results/](results) that records
the commit it was measured on, the command and the host. Later commits were not measured again. The
Linux results were measured under WSL2 on an Intel Core Ultra 7 258V laptop.
[docs/measurements.md](docs/measurements.md) gives the method and the limits of each.

### Power loss: 1,062 cuts, no forbidden state

![What the flash held after each power cut, by kind of flash operation](results/power_loss.png)

*Left panel, one row per kind of flash operation (`meta` is the update log). Blue: the flash read as
the state before the operation. Orange: as the state after it. Red would be a failed check; there is
none.*

Each run cuts one flash operation, restarts the board through the bootloader and then makes the next
update. After the cut, the flash must read as the state before or after the cut operation. Every
start must boot the image that a separate model of the state machine names. A trial must never start
more than three times. Anything else counts as a forbidden state. (The plots call it an invariant
violation, and they call each run a trial.)

| Supply cut during (name in the plot) | Cuts | Forbidden states | Failed next updates |
|---|---|---|---|
| writing an update with the local flash tool (`stage`) | 400 | 0 | 0 |
| a download over the bus, node running (`download`) | 200 | 0 | 0 |
| the boot of a trial: attempt, confirm, rollback (`boot`) | 462 | 0 | 0 |

These are the Linux programs on the flash model, which lacks some ways a real part can fail
([limitations](#honest-limitations)). In the first two rows the image being written was small,
9,256 bytes, so that each operation could be cut several times.
[results/power_loss.json](results/power_loss.json)

### Updates over the bus: 60 of 60

| Linux build, modelled 500 kbit/s bus | Result |
|---|---|
| Updates over SocketCAN, erase to confirm | 50 of 50 |
| Updates over the UDP bus | 10 of 10 |
| Time for 252,560 bytes (SocketCAN, median) | 23.3 s, of which erase 2.8 s and transfer 20.4 s |
| Transfer rate in the same updates (median) | 12.4 kB/s |
| Bus load, telemetry only | 7.7 % (7.6 % predicted from the DBC with typical bit stuffing) |
| Bus load during a download | 47.7 %, telemetry still running |

The bus is not the bottleneck. In a separate measurement of the transfer, a 1,024-byte block needed
36.8 ms of bus time but took 83.0 ms (median), because the node handles at most two diagnostic
events (a frame received, or a frame reported sent) per 1 ms tick. That limit alone accounts for
79.0 ms. The times include the modelled flash (45 ms per sector erase) and the laptop's scheduling.
The tester confirmed all 60 updates; none was left to the node's own 5 s check.
[results/updates.json](results/updates.json),
[results/isotp_throughput.json](results/isotp_throughput.json),
[results/bus_load.json](results/bus_load.json) ([plot](results/bus_load.png))

### Bus off: 600 recoveries

![Error counter on the way to bus off, recovery time and hold-off](results/bus_off.png)

*Top left: the transmit error counter (TEC) climbs to bus off as the rules say. Bottom centre: the
wait before each recovery doubles while a short circuit stays on the bus.*

| 500 kbit/s | Result | Decided by |
|---|---|---|
| Failed transmissions until bus off | 24 under a short, 32 for injected transmit errors | controller model |
| Recovery sequence | 1,408 bit times (2.816 ms), the ISO 11898-1 minimum, in 200 of 200 runs | controller model |
| Wait before recovery, short left on | about 100, 200, 400, 800, then 1,600 ms | the node's policy |
| Short removed to first frame sent (median) | 103.4 ms, mostly the 100 ms wait | policy, model and host |

There were 200 runs at each of 125, 500 and 1,000 kbit/s. After every recovery the first heartbeat
carried fresh data and the trouble code was reported. The first two rows show that the model
follows the standard. They are not measurements of a silicon controller.
[results/bus_off.json](results/bus_off.json)

### Cortex-M3: stack and memory

![Stack peak of each task, and memory use against budget, on the Cortex-M3](results/target.png)

*Left: blue is the peak the node reports, orange the peak found by scanning the stack's fill pattern
from outside. Margins are after a 64-byte reserve. W1 to W5 are five workloads, run five times each;
W4, the update over the bus, is measured before its reset (W4/A) and after it (W4/B).*

| Cortex-M3 build, `-Os` | Used | Available |
|---|---|---|
| Bootloader code and constants | 22,788 bytes | 65,536 bytes |
| Node image payload, per slot | 72,032 bytes | 1,048,320 bytes |
| Node RAM, main stack included | 88,032 bytes | 130,816 bytes |
| Deepest task stack (`flash`) | 1,364 bytes | 2,048 bytes |

The stack peaks are the deepest points seen in 25 QEMU runs, which include updates over the bus and
bus-off recoveries. They are not proven bounds. The node's RAM includes the CAN controller model,
which a product would not have.

In 5 of 5 runs a complete UDS update was downloaded, booted as a trial and confirmed. The bus-off
test ran six times. In five runs the trial went bus off, recovered and was still confirmed. The
other run was discarded and repeated, because the watchdog reset the node unexpectedly. A stall of
the host can cause that, but the cause was not established. QEMU is not cycle-accurate, so no time
is quoted from it. [results/target.json](results/target.json)

### Timing on the Linux host

| Microseconds, SocketCAN: median / p99.9 / max | Telemetry only | Half the bus flooded | During downloads |
|---|---|---|---|
| Start delay of the 10 ms sensor task, from the moment its tick was due (almost all of it is the lateness of the tick itself) | 54 / 407 / 979 | 40 / 770 / 997 | 47 / 500 / 1,618 |
| From the actual release of the sensor task until that sample's pack-current frame is sent (the tick's lateness not included, so this can be shorter than the row above) | 367 / 744 / 1,352 | 334 / 796 / 983 | 366 / 783 / 7,533 |

**This is the timing of Linux threads under WSL2, not of a microcontroller.** Over the UDP bus the
longest start delay was 4,188 µs. The figures also depend on the state of the laptop: in an earlier
run of the same commit the median start delays were 2.2 to 3.2 times as long, and the cause was not
found ([details](docs/measurements.md#the-final-runs)).

The stock FreeRTOS POSIX port ran its 1 ms tick 7.4 % slow in the recorded run, and the error varies
from run to run. The project therefore locks the tick to the system clock, without changing the
kernel ([platform/posix/posix_tick.c](platform/posix/posix_tick.c)).
[results/node_timing.json](results/node_timing.json),
[results/platform_timing.json](results/platform_timing.json)

## How it is verified

| Question | Evidence |
|---|---|
| Is every step of an update safe to interrupt? | [A unit test](tests/unit/test_boot_cuts.c) cuts every flash operation of its update sequences, and every program at every unit: 33,093 cuts on three flash geometries. A reference model written from the state table judges each one. [bench/power_loss.py](bench/power_loss.py) then cuts the real programs. |
| Are the CAN error rules right? | [Unit tests](tests/unit/test_can_fc.c) check each rule with the specification's numbers written out. [System tests](tests/system/test_can_faults.py) apply a short, a bus held dominant and a missing acknowledgement to the running node. |
| Is the C code checked against anything but itself? | ISO-TP and UDS run against the Python libraries `can-isotp` and `udsoncan`. E2E is checked against AUTOSAR's published vectors. Frame lengths agree with a separate Python implementation on more than 100,000 frames. |
| Do the bootloader's checks before the jump work? | Each has a test that fails without it ([list](docs/target.md#every-check-and-the-test-that-fails-without-it)). |
| Do fixed bugs stay fixed? | Every entry of the [bug log](docs/bug-log.md) has a patch that puts the bug back. CI applies each patch and requires the entry's tests to fail. |

Three bugs from the log: the receive task could
[fall behind a full 1 Mbit/s bus](docs/bug-log.md#007-the-receive-task-took-fewer-frames-per-tick-than-a-full-1-mbits-bus-delivers)
of the shortest frames; an abort in the controller model also
[took back frames loaded after it](docs/bug-log.md#006-an-abort-took-back-frames-the-driver-loaded-after-it);
and simulated interrupts could
[nest until a task's stack overflowed](docs/bug-log.md#002-interrupt-handlers-could-stack-up-until-the-task-stack-overflowed).

CI requires 95 % line and 85 % branch coverage in `lib/` and in `platform/common/`, the portable
code. It runs clang-tidy and cppcheck with its MISRA C:2012 addon. That is not a claim of MISRA
compliance: the [deviations](docs/misra-deviations.md) are listed.

## Try it

Ubuntu 24.04, natively or under WSL2 (there, clone into the Linux home directory, not onto the
Windows drive). No hardware and no CAN driver needed. Use a machine that is not busy: if Linux
starves the node for half a second, the simulated watchdog resets it.

```bash
sudo apt-get update
sudo apt-get install git build-essential cmake ninja-build python3-venv
git clone --recurse-submodules https://github.com/dcgursoy/freertos-can-node.git
cd freertos-can-node
scripts/setup-python.sh && source .venv/bin/activate
scripts/build.sh release

# two versions of the firmware, and a flash with version 1.0.0 in slot A
rm -rf build/demo && mkdir -p build/demo
strip -o build/demo/node build/release/bin/fcn_node
python -m fcn_tools.image pack --version 1.0.0 --target host build/demo/node build/demo/v1.img
python -m fcn_tools.image pack --version 1.1.0 --target host build/demo/node build/demo/v2.img
build/release/bin/fcn_flash factory --flash-file build/demo/flash.bin build/demo/v1.img

# the board: the bootloader starts the node, and again after a requested reset (status 10)
# or a watchdog reset (11)
while build/release/bin/fcn_boot --flash-file build/demo/flash.bin \
      --retained-file build/demo/cell.bin; [[ $? == 1[01] ]]; do :; done
```

In a second terminal, in the same directory:

```bash
source .venv/bin/activate
python -m fcn_tools.monitor udp:29500 --seconds 5                      # decoded, checked telemetry
python -m fcn_tools.flasher --can udp:29500 --report build/demo/report.json build/demo/v2.img
```

The monitor can mark the first frame of a protected message `WRONGSEQUENCE`, because it joins in the
middle of the counter's cycle.

The flasher ends with `result: confirmed`, and the node now runs 1.1.0 from slot B. If it ends with
`result: failed`, the machine was probably too busy: run the flasher command again. Stop the board
with Ctrl-C, then cut the power in the middle of the next update:

```bash
# the supply fails in the 600th flash operation; 7 is the seed for how that operation tears
build/release/bin/fcn_flash stage --flash-file build/demo/flash.bin --flash-cut 600:7 \
    build/demo/v1.img
```

Run the `while` loop again: slot A is half written, and the bootloader starts 1.1.0 from slot B.

Excerpts from a run of these commands, first the monitor, then the board's log before the update,
after it, and after the power cut:

```
1796876688.125420  010  BMS_Fault           e2e OK             c=9   FaultActive=0  FaultConfirmed=0  FaultMostRecent=NONE  FaultWarning=0  FaultClearCount=0
1796876688.134886  030  BMS_Heartbeat       PeriodCounter=701  TickCount=7010 tick
1796876688.135124  040  BMS_CellVoltages1   e2e OK             c=5   Cell1Voltage=3.621 V  Cell2Voltage=3.612 V  Cell3Voltage=3.626 V  Cell4Voltage=3.601 V
1796876688.136685  050  BMS_Temperatures    e2e OK             c=10  Temp1=25 degC  Temp2=25 degC  Temp3=26 degC  Temp4=25 degC

[177781.842243] I app: started by the bootloader: slot A, the confirmed image, image 1.0.0
[177825.590943] I app: started by the bootloader: slot B as a trial, attempt 1 of 3, image 1.1.0
[177830.293667] I boot: metadata: record 5 (begin of slot A) of 5 valid, slot A writing -, slot B confirmed 1.1.0, trial attempts used 0 of 3
[177830.298664] I app: started by the bootloader: slot B, the confirmed image, image 1.1.0
```

## Reproducing everything

In the clone from [Try it](#try-it), with the virtual environment active:

```bash
# the last three packages are for the Cortex-M3 build
sudo apt-get install can-utils cppcheck clang-tidy clang-format \
     gcc-arm-none-eabi libnewlib-arm-none-eabi qemu-system-arm

scripts/vcan-up.sh               # SocketCAN interface vcan0, for the tests and benches that use it

# native Ubuntu 24.04 only: lifts a security restriction, until the next boot. One bug-log test
# deletes a CAN interface in a private network namespace, which Ubuntu otherwise forbids
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0

scripts/check.sh                 # the checks CI runs, on both builds; its main steps:
scripts/static-analysis.sh       #   clang-format, cppcheck, MISRA addon, clang-tidy
scripts/test-unit.sh             #   unit tests and self-tests of the Linux layer, ASan and UBSan
scripts/test-tsan.sh             #   code shared between threads, under ThreadSanitizer
scripts/coverage.sh              #   the coverage gate
scripts/test-system.sh           #   the node as a process, watched from the bus
scripts/test-target.sh           #   the Cortex-M3 build in QEMU
scripts/buglog-verify.sh         #   puts each logged bug back; its tests must fail
                                 #   (--target: the bugs of the Cortex-M3 build)

PYTHONPATH=$PWD/tools python bench/run_all.py   # all results and plots, about 2 h 20 min
```

The benches need `vcan0`, an idle machine and a committed tree ([bench/README.md](bench/README.md)).
Exit status 75 from `check.sh`, `test-system.sh` or `buglog-verify.sh` means that only timing
tolerances were missed: a C self-test exits with 75, a Python test raises `TimingToleranceMissed`,
and such a test, and nothing else, is repeated once. `test-unit.sh` reports such a miss as a failed
test whose log has `exit status 75, expected 0 (attempt 2)`. A busy machine can also push a unit
test past its time limit, which `coverage.sh` shows as `Timeout`. In each case, repeat the script on
an idle machine. The protocol's own timers (N_Bs, N_Cr, S3server) are not timing tolerances, except
in a test marked `timing` that judges such a time itself: the system tests on the diagnostic
connection need the host to keep to them, as any tester must, and fail outright when it misses one
([docs/diagnostics.md](docs/diagnostics.md#the-protocols-own-timers-in-the-system-tests)).

If the clone is on a Windows drive, set `FCN_BUILD_ROOT` and `FCN_VENV` to directories on the Linux
filesystem before the first build, and use them in place of `build` and `.venv` in the commands
above.

The stock WSL2 kernel has no `vcan` module; [docs/wsl-vcan.md](docs/wsl-vcan.md) shows how to add it.
Without it the node runs on the UDP bus and the SocketCAN tests are skipped, but `buglog-verify.sh`,
and so `check.sh`, fails at entry 008, whose test needs the module.

## Repository layout

```
app/          the FreeRTOS application: tasks, telemetry, faults, diagnostics, update
lib/          portable C modules without OS calls or malloc: CAN, E2E, ISO-TP, UDS, DTC, boot
platform/     the hardware interface, its two implementations (posix/, cm3/) and the bootloaders
dbc/          the CAN database; the C codec in app/gen/ is generated from it
config/       FreeRTOS configuration for each build, MISRA suppressions
cmake/        compiler settings (C11, warnings as errors) and the cross toolchain
tests/        unit, Linux layer, Python tools, system and Cortex-M3 tests
tools/        Python: bus monitor, UDS flasher, reference models, QEMU bridge, codec generator
bench/        one script per measurement
results/      measured data (JSON) and plots
scripts/      one script per build, test and analysis step
docs/         design documents, measurement methods, bug log
third_party/  FreeRTOS-Kernel and Unity, pinned submodules
```

## Honest limitations

- **Nothing has run on real hardware.** The next step is a board with a real CAN controller and
  flash.
- **The CAN model works on whole frames.** It has no bit timing or sampling, and it supplies the
  acknowledgement itself. The link into QEMU is slower than a busy bus, so bus floods were tested
  only on the Linux build.
- **The flash model is simpler than a real part.** It has no weak bits, error-correcting code,
  wear-out or erase suspend, so the power-loss result holds for this model only. In QEMU the node
  also runs from the memory it is programming, which many real flash parts do not allow.
- **No execution time was measured on a target.** The response-time analysis holds only on a bus
  without faults and while no job exceeds its assumed budget. Its smallest margin is thin: 2 µs of
  a 1,000 µs deadline, for `can_tx`.
- **Updates are checked for integrity, not origin.** There are no signatures, no protection
  against installing an older version, and no access control on the download. The bootloader
  cannot be updated. [docs/update.md](docs/update.md#what-a-product-would-add) describes what a
  product would add.
- **A healthy trial can be rolled back** if the supply fails during its third start, before the
  confirmation is written. The update then has to be repeated.
- **Trouble codes are kept in RAM** and are lost at a reset.

## Phases

The project was built in nine phases. The bug log, the measurement notes and the commit
messages date things by them.

| Phase | Content |
|---|---|
| 0 | Repository, FreeRTOS kernel, build presets, host platform layer, unit tests, sanitizers, coverage, static analysis, CI |
| 1 | CAN stack: CRCs, frame bit timing, controller model with fault confinement, transmit queue, SocketCAN and UDP transports, CAN tasks |
| 2 | Application: tasks and IPC, DBC, end-to-end protection, telemetry |
| 3 | Fault handling: trouble codes, the fault frame, watchdogs, reset cause |
| 4 | Simulated NOR flash, bootloader, A/B update logic |
| 5 | ISO-TP, UDS download, end-to-end update |
| 6 | Measurements and plots |
| 7 | Cortex-M3 build in QEMU with a real bootloader jump, and a UDS update over CAN onto it |
| 8 | Fixes from a review of the earlier phases and from mutation testing of the Python tools; this README and the final documentation |

## Licence

MIT, see [LICENSE](LICENSE). FreeRTOS-Kernel and Unity are also MIT-licensed.
