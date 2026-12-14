# Bug log

Real defects that a test caught while this project was being built. Three rules keep the log
honest:

1. An entry exists only if a test actually failed because of the bug. Design changes, tooling
   problems and review remarks that no test backs up are not listed here.
2. An entry is written together with the fix, with the output of the failing test saved under
   `docs/buglog/<id>/failing-output.txt`. That file is the record of a run, not a document kept
   current, and so are the outputs quoted in the entries: a `file:line` in them is a line of the
   sources that run used, which the entry names. The tests move as the sources grow, so find a
   check by the name of its test, which the output gives with the line.
3. Every entry carries `reintroduce.patch`, which puts the bug back into the current sources,
   and one or more `test*.sh`: the test that caught the bug and, where one was added with the
   fix, the regression test. `scripts/buglog-verify.sh` works on a scratch copy: it requires
   every test to pass without the patch and to fail with it, and the patched sources to
   build. CI runs that script, so an entry whose bug cannot be re-created, or whose test
   stopped noticing it, breaks the build. An entry whose bug only the target shows carries the
   marker `target` and is verified on the cm3 preset in QEMU by `--target`, which CI's target
   job runs.

```bash
scripts/buglog-verify.sh
scripts/buglog-verify.sh --target
```

| # | Phase | What was wrong | Caught by |
|---|---|---|---|
| [001](#001-the-stack-report-read-the-stack-of-a-task-that-no-longer-existed) | 0 | The stack report read the idle task's stack after the kernel had deleted the task | system test of the node's statistics |
| [002](#002-interrupt-handlers-could-stack-up-until-the-task-stack-overflowed) | 0 | Simulated interrupt handlers could run on top of each other without bound; an interrupt storm overflowed the task's stack | interrupt-storm self-test written during the review of phase 0 |
| [003](#003-a-suspended-scheduler-made-the-tick-run-fast-and-then-stand-still) | 0 | While a task held the scheduler suspended, the locked tick took the kernel's deferred ticks for lost ones: time ran several times too fast, then stood still | suspended-scheduler self-test written during the review of phase 0 |
| [004](#004-a-short-set-at-the-instant-a-received-frame-was-due-to-start-let-the-frame-through) | 1 | In the CAN controller model, a bus short set exactly at the start of a queued received frame took effect a frame late, and the frame was delivered | unit test of the controller model |
| [005](#005-frames-from-other-nodes-went-onto-the-bus-ahead-of-the-nodes-own-whatever-their-priority) | 1 | In the CAN controller model, every frame read from the transport went onto the bus ahead of the node's own mailboxes, whatever its priority: a flood of 0x700 just above the bus capacity kept the status frame 0x030 off the bus for as long as it lasted | flood test written during the review of phase 1 |
| [006](#006-an-abort-took-back-frames-the-driver-loaded-after-it) | 1 | On the host, an abort of the transmit mailboxes also took back the frames the driver loaded right after it, whenever they were still on their way to a mailbox when the hardware thread served the abort | platform test written during the review of phase 1 |
| [007](#007-the-receive-task-took-fewer-frames-per-tick-than-a-full-1-mbits-bus-delivers) | 1 | The receive task took at most 16 frames per tick, fewer than a full 1 Mbit/s bus delivers: the receive FIFO overran for as long as such a load lasted | flood at 1 Mbit/s during the review of phase 1; system test added with the fix |
| [008](#008-a-can-transport-that-went-away-went-unnoticed) | 1 | A SocketCAN interface deleted under the running node went unnoticed: frames were still reported sent, nothing was logged, and the node exited 0 | run that deleted the node's interface during the review of phase 1; system test added with the fix |
| [009](#009-the-stack-report-left-out-the-frame-of-the-task-function) | 0 | The stack depth was counted from the frame of `plat_task_enter()`, so a buffer in a task function's own body never appeared in the report | review of phase 1 (a buffer planted in a task's body); stack self-test added with the fix |
| [010](#010-the-image-found-the-files-still-locked-by-the-bootloader-it-had-replaced) | 4 | The bootloader kept the flash and the retained cell locked up to its exec and left their release to the exec; when another process held a reference to the bootloader's memory map at that moment, the locks outlived the exec and the image it had started found both files "in use" | asan run of the system tests on CI (GitHub's ubuntu-24.04 runner); platform and system tests added with the fix |
| [011](#011-a-tick-made-up-for-a-late-one-kept-the-count-a-tick-ahead-of-the-clock) | 0 | The locked tick made up a tick that was only late (pending on the thread of a task switched out) and was meant to give the one too many back, but decided that right after a raise, where a count one ahead looks on time: the tick count ran a tick ahead of the clock for long stretches, and tasks were released up to a tick before their tick was due | the node_timing bench of phase 6; unit test of the tick's decision added with the fix |
| [012](#012-the-next-start-found-the-files-still-locked-by-the-run-that-had-just-ended) | 3 | Every end of a process that did not close the flash file and the retained cell first (a power cut in the flash tool or the bootloader, every reset of the node, the shutdown guard, the test payloads) left their locks to the kernel; when another process held the ended one's memory map for a moment, the locks outlived the exit, and the next program started on the files found them "in use" | asan run of the system tests on CI (GitHub's ubuntu-24.04 runner); platform and system tests added with the fix |
| [013](#013-a-test-read-a-window-of-one-byte-enums-as-an-array-of-int) | 2 | A unit test of the E2E state machine compared its window, an array of enums, as an array of int; right on x86-64, where an enum is an int, wrong on the Cortex-M3, where it is one byte, and the check read past the array | the unit test itself, the first time it ran on the Cortex-M3 in QEMU (phase 7) |
| [014](#014-a-frame-from-another-node-could-end-on-the-bus-before-it-was-sent) | 1 | On the host, a pass of the CAN controller's thread read the clock before it read the transport, and gave a frame that came in between a time from before it was sent: on a free bus the frame ended on the modelled bus before it was sent, and the driver was given that end of frame | platform test of the host CAN controller under ThreadSanitizer (phase 8), in a few runs in 100; platform test added with the fix |
| [015](#015-a-boards-run-that-did-not-stop-in-order-passed-the-end-of-a-test-or-a-bench-session) | 5 | The end of a system test, and later of a bench session, stopped the current run of a Board before checking the runs; a run killed for ignoring SIGTERM, or one that ended with a status that is not a reset, then counted as seen, and the test or the session passed | unit test of the bench runner, written in the mutation sweep of the Python tools (phase 8); harness test added with the fix |

---

## 001 The stack report read the stack of a task that no longer existed

**Found** 2026-11-15, Phase 0, on the first run of the system tests, by
`tests/system/test_smoke.py::test_runs_for_the_requested_time_and_reports_statistics`:

```
E           assert 511584 < (256 * 1024)
```

The node's statistics claimed the idle task had used 511,584 bytes of its 524,288-byte stack.

**Cause.** On the host, a task's real stack depth is measured by painting the unused part of
its pthread stack when the task starts and scanning for the first overwritten byte later
(`platform/posix/posix_stack.c`). The statistics were written by `main()` after the scheduler
had stopped. Stopping the scheduler makes the kernel delete the idle task; the POSIX port then
cancels and joins that task's thread, and the C library releases the thread's stack pages. The
scan therefore read zero-filled pages where the paint pattern used to be, found "used" memory
at the very bottom of the stack and reported the whole stack as consumed. Every other task
looked fine, because their threads are only parked, not deleted, when the scheduler ends; that
is also why the platform self-test, which did not register the idle task yet, had passed.
Reading the stack of an exited thread could just as well have faulted.

**Fix.** The platform records every task's peak just before it tells the scheduler to end
(`posix_stack_freeze()`, called from `plat_end_scheduler()`), while all threads still exist,
and reports the recorded values from then on.

**Regression test.** `plat_selftest stack` now registers the idle task too and fails if the
report after shutdown is missing it or shows any task using more than half its stack. The
system test that found the bug stays as it was.

**Evidence.** [failing output](buglog/001-stack-report-after-shutdown/failing-output.txt),
[patch that re-creates the bug](buglog/001-stack-report-after-shutdown/reintroduce.patch).
The verification runs both the system test that found the bug (`test.sh`) and the regression
self-test (`test-regression.sh`) against the patch. The bug was found and fixed before the
repository's first commit, so no commit contains it; the patch is the way to see it fail. The
line number in the failing output is that of `tests/system/test_smoke.py` in `7a347ab`.

---

## 002 Interrupt handlers could stack up until the task stack overflowed

**Found** 2026-11-15, in the review of phase 0. Reading `platform/posix/posix_irq.c`, the
reviewer doubted the comment that said nothing could unblock signals before the handler was
done, and proved the doubt with a test: the self-test's interrupt source changed to raise the
line in a tight loop.

```
$ plat_selftest irq signal 0 2 1
Segmentation fault (core dumped)
```

Phase 0's own tests had passed because they never raised faster than about 3 kHz and did not
look at how deep the handler nested. With the nesting counter that the fix added, the old
code fails the ordinary 4 kHz test as well: handlers 8 deep and 13.7 KiB of stack where one
handler needs 2 KiB, and 25 deep at 10 kHz (depths as measured then, counted from the frame of
`plat_task_enter()`; see entry 009).

**Cause.** A simulated interrupt is a signal handled on the thread of the running task. The
handler must run with signals blocked from entry to return, as an ISR runs with its own
interrupt masked. The handler called `vPortEnterCritical()` and `vPortExitCritical()` around
its work, and a context switch requested by an ISR does the same inside `vPortYield()`. In the
FreeRTOS POSIX port, leaving the outermost critical section calls
`pthread_sigmask(SIG_UNBLOCK, all signals)`. So every signal was unblocked while the handler's
frame was still on the stack, and a signal that was already pending was delivered right
there, on top of it. That handler ended the same way, and so on: the depth grew by one for
every interrupt that arrived before the previous handler had returned, and nothing bounded
it. Each level costs about 1.7 KiB of the task's stack. The port's own tick handler does not
have the problem because it adjusts the nesting counter directly, which only code inside
`port.c` can do.

This was not a cosmetic limit: the CAN controller model of phase 1 raises this interrupt
once per frame and has a mode without pacing.

**Fix.** `pthread_sigmask()` is intercepted at link time (`-Wl,--wrap=pthread_sigmask`, the
mechanism already used for the tick). While a thread is inside the interrupt handler, a
request to unblock signals is dropped; the mask is restored when the handler returns, which
is what happens for the tick handler too. The kernel submodule stays unmodified.

**Regression test.** `plat_selftest irq` now reports the deepest handler nesting and the
deepest stack use of any task and fails if the nesting exceeds 1 or a stack exceeds 48 KiB,
and a period of 0 turns the source into an interrupt storm. CTest runs the storm in both
delivery modes (`platform_irq_storm_signal`, `platform_irq_storm_poll`), under ASan and UBSan
like every other test. With the fix a storm ends with nesting 1, 2 KiB of stack as measured
then (6.4 KiB counted from the top of the stack, as since entry 009) and no raise left
unserved; `results/platform_timing.json` (`interrupt_storm`) has the measured rates.

**Evidence.** [failing output](buglog/002-nested-interrupt-handlers/failing-output.txt),
[patch that re-creates the bug](buglog/002-nested-interrupt-handlers/reintroduce.patch).
The bug is in commits `7a347ab` to `e3c2f4b`.

---

## 003 A suspended scheduler made the tick run fast and then stand still

**Found** 2026-11-15, in the review of phase 0. The reviewer asked what the tick-locking code
sees while a task holds the scheduler suspended, and measured it: a task that calls
`vTaskSuspendAll()`, works for 20 ms and calls `xTaskResumeAll()`.

```
$ plat_selftest suspend 20
the tick count advanced by 106 ticks while the scheduler was suspended for 20001 us
the tick count advanced by 1 ticks in the 100000 us after the scheduler was resumed
```

Twenty milliseconds of work moved FreeRTOS time forward by 106 ms, every timeout in the
system that lay within those 106 ms expired at the same instant, and then the tick stood
still while the wall clock caught up: one tick in the following 100 ms. A 100 ms suspension
gave 518 ticks. Nothing in phase 0 keeps the scheduler suspended that long, so no test had
seen it.

**Cause.** The platform keeps the tick locked to the wall clock by comparing the ticks that
should have happened with the ticks the kernel has counted, and raising a replacement for
each one that is missing ([posix_tick.c](../platform/posix/posix_tick.c)). It took "the ticks
the kernel has counted" from `xTaskGetTickCount()`. While the scheduler is suspended that
count does not move: the kernel takes every tick interrupt, notes it in `xPendedTicks`, and
adds them all to the tick count when the scheduler resumes. So each tick taken during the
suspension looked lost. The loop raised replacements, several per millisecond, the kernel
faithfully noted every one of them, and on resume all of them were added to the tick count.
From then on the count was ahead of the clock, and the loop waited for the clock to catch
up.

**Fix.** The loop now counts tick interrupts where the kernel takes them: the tick hook
increments a counter (`posix_tick_taken()`), and that counter is what is compared with the
wall clock. The kernel calls the tick hook once for every tick interrupt, whether the
scheduler is suspended or not, and does not call it again when the noted ticks are replayed.
A side effect: the tick thread no longer reads a kernel variable it has no business reading.

**Regression test.** `plat_selftest suspend <ms>` suspends the scheduler for the given time
and fails unless the tick count advanced by the time that passed, both during the suspension
and in the second after it (the task blocks for 1000 ticks, and their wall time is compared
with them). CTest runs it with 20 ms (`platform_tick_suspended_scheduler`). With the fix:
20 ticks during, 1000 after. (Until the review of the tests the second interval was 100 ms
of busy-waiting with a tolerance of 3 ticks; see `tests/platform/plat_selftest.c` for why
both changed.)

**Evidence.** [failing output](buglog/003-tick-count-while-suspended/failing-output.txt),
[patch that re-creates the bug](buglog/003-tick-count-while-suspended/reintroduce.patch).
The bug is in commits `7a347ab` to `c754d4c`.

---

## 004 A short set at the instant a received frame was due to start let the frame through

**Found** 2026-11-15, by the unit tests of the CAN controller model while it was written
(phase 1). The test `test_a_received_frame_due_to_start_at_the_instant_of_a_short_never_passes`
queues two received frames back to back and shorts the bus exactly at the start of frame of
the second.

```
test_can_ctrl.c:1185:test_a_received_frame_due_to_start_at_the_instant_of_a_short_never_passes:FAIL: Expected 1006000 Was 1106000:next wake-up
```

The short took effect 50 bit times late, after the second frame, and that frame was delivered
to the driver although the bus was shorted at its start of frame.

**Cause.** A fault set while a frame is on the wire takes effect after that frame
(`lib/can/can_ctrl.h`, "A fault that begins or ends while a frame is on the wire takes effect
from the next frame"). To find "the frames on the wire", `free_after_started()` walks the queue
of received frames and stops at the first one that has not started yet. Its test was
`start_ns > at_ns`, so a frame starting at exactly the instant of the fault counted as already
started. Everywhere else the model applies an input before the events of its own instant: a
transmission due to start at the instant a fault is set starts under the fault. The two rules
disagreed at a single nanosecond.

**Fix.** `start_ns >= at_ns`: a frame due to start at the instant of the fault has not started.
The rule is now written next to the function.

**Regression test.** The test that found it, in `tests/unit/test_can_ctrl.c`. Since the fix
of bug 005, the second frame of that test waits for the bus instead of being placed in
advance, so the comparison this fix changed no longer decides its outcome.
`test_a_received_frame_placed_at_the_instant_of_a_short_never_passes`, next to it, first polls
at the frame's start of frame, so that the frame is on the timeline at the instant of the
short. It is the test that fails with `reintroduce.patch` since the fix of 005:

```
tests/unit/test_can_ctrl.c:1481:test_a_received_frame_placed_at_the_instant_of_a_short_never_passes:FAIL: Expected 1006000 Was 1106000:next wake-up
```

**Evidence.** [failing output](buglog/004-fault-at-the-start-of-a-queued-frame/failing-output.txt)
(the original test, before the fix of 005),
[patch that re-creates the bug](buglog/004-fault-at-the-start-of-a-queued-frame/reintroduce.patch).
The bug never reached a commit. The patch changes only `lib/can/can_ctrl.c`, so the failing
output and the first excerpt above cite the lines of `tests/unit/test_can_ctrl.c` in `a4039fa`,
the commit with the fix; the second excerpt cites them in `9b0b287`, the fix of 005.

---

## 005 Frames from other nodes went onto the bus ahead of the node's own, whatever their priority

**Found** 2026-11-16, in the review of phase 1. The reviewer flooded the node's bus with
8-byte frames 0x700, a little faster than the bus can carry them, and counted the node's
status frames 0x030. For as long as the flood lasted, almost none got out, although on a real
bus 0x030 wins arbitration against 0x700 at every frame boundary. With the bug put back, the
system test added with the fix (a flood at 1.2 times the capacity of a 125 kbit/s bus, 1.5 s)
fails on both transports:

```
E           AssertionError: status counter 1 followed by 133
```

After the first period's value, the next one on the bus was that of period 133. The node had
published 160 values and replaced 132 of them (`superseded`), and only 28 reached the bus.

**Cause.** `can_ctrl_wire_rx()` put each frame read from the transport on the bus timeline at
once: ending at its arrival, or, if the bus was busy, right after everything already placed.
It then moved the bus-free time past the frame. The node's own frame could start only at that
bus-free time. So the wire queue, up to 64 frames (about 15 ms at 500 kbit/s), was a
reservation of the bus ahead of every mailbox, decided before any arbitration. Under a steady
flood the host glue refilled the queue on every pass, and the node never got the bus. Two
things kept this hidden. The documentation said the model sends "the highest-priority mailbox
first", and that was true among the node's own frames only. The unit test
`test_a_transmission_requested_while_frames_are_being_received_starts_after_them` asserted the
inverted order (a 0x009 of the node after a queued 0x2AA). No system test offered more traffic
than the bus carries.

**Fix.** A received frame that could not have passed by the time it is handed in now waits in
the wire queue, as a frame waits in the transmit buffer of its sender. Whenever the bus
becomes free, the node's best mailbox and the oldest waiting received frame arbitrate, as on a
real bus: the smaller arbitration key starts. Equal keys, which two nodes may not send, go to
the received frame. A frame handed in that finds the bus free, with no other received frame
waiting, still ends at its arrival. Received frames keep their arrival order, and the queue
and `wire_overruns` keep their meaning. `lib/can/can_ctrl.h` states each modelling decision
(ARBITRATION, Receive).

**Regression test.** The unit tests of "2b. arbitration against received frames" in
`tests/unit/test_can_ctrl.c`. The test that asserted the inversion was rewritten as
`test_a_frame_of_this_node_goes_before_a_waiting_received_frame_with_a_larger_key`. The
section also has the mirror case, ties, the arrival order, the best mailbox, a frame handed in
at the instant the bus becomes free, the late-caller rule, and a flood in model time: each
frame of the node waits at most for the one frame on the bus. Then
`tests/system/test_can_flood.py`, on both transports: every status value is on the bus or
counted as replaced, and every flood frame is delivered or counted (`wire_overruns`,
`rx_overflow`). Its timing twin asserts that no value is replaced and that the period holds on
the wall clock.

**Evidence.** [failing output](buglog/005-received-frames-ahead-of-the-mailboxes/failing-output.txt),
[patch that re-creates the bug](buglog/005-received-frames-ahead-of-the-mailboxes/reintroduce.patch).
The verification runs the unit test (`test.sh`) and the system test (`test-flood.sh`). The bug
is in commit `a4039fa`. The failing output cites the lines of the tests in `9b0b287`, the
commit with the fix; it was saved before that commit changed `tools/fcn_tools/bus.py`, so
`bus.py:115` is the assertion of `status_gaps()` as it was in `a4039fa`.

---

## 006 An abort took back frames the driver loaded after it

**Found** 2026-11-16, in the review of phase 1. Reading the abort path of the host CAN
controller, the reviewer saw that serving an abort emptied the whole transmit ring. That ring
can hold requests the driver made after the abort. A platform test confirmed it: whether a
frame loaded right after `plat_can_abort_tx()` went out or came back aborted depended on how
soon the host ran the hardware thread. With the bug put back, the regression test added with
the fix loses every one of its 50 fresh frames:

```
tests/platform/test_posix_can.c:778:test_a_frame_loaded_right_after_an_abort_is_not_aborted:FAIL: Expected 0 Was 50:frames loaded after the abort were aborted
```

**Cause.** `plat_can_abort_tx()` sets a command bit and wakes the hardware thread
([posix_can.c](../platform/posix/posix_can.c)). The driver's transmit requests reach the
mailboxes through a ring, which the hardware thread empties into the mailboxes on each pass.
When it served an abort, it aborted the frames in the mailboxes and then reported every request
still in the ring as aborted too. A comment next to that loop assumed that a request still on
its way to a mailbox was made before the abort. A request the driver made after
`plat_can_abort_tx()` had returned, but before the hardware thread's next pass, was in the ring
as well, and it was aborted with the rest. The CAN transmit task does exactly this: it requests
the abort and, in the same activation, loads the frames the queue hands out (`carry_out()` and
`load_mailboxes()` in [can_io.c](../app/can_io.c)). A mailbox abort on a real controller
affects only the frames that are loaded when it is requested.

**Fix.** Every transmit request carries a submission serial, which `plat_can_tx()` takes from a
counter. `plat_can_abort_tx()` stores the counter's value as the abort mark before it sets the
command. The hardware thread aborts the frames in the mailboxes, and from the ring only the
requests with a serial before the mark; the comparison holds across the wrap of the counter.
The first later request ends the drain, and it and the ones behind it are loaded as usual.
Nothing is loaded while an abort is pending, so when an abort is served, the mailboxes hold
only frames made before it. The loading loop takes a request from the ring before it looks for
a pending abort: the driver sets the abort's command before it pushes a later request, so a
request taken that was made after an abort always finds the command set and waits for the abort
to be served. (Looking first and taking afterwards, as the first version of the fix did, left a
window of two operations in which a fresh frame could still be loaded and then aborted; the
verification of the fix found it by widening the window.)
[plat_can.h](../platform/include/plat_can.h) now states the contract: a frame loaded after the
call returned is not affected, however soon after it comes.

**Regression test.** `tests/platform/test_posix_can.c`.
`test_a_frame_loaded_right_after_an_abort_is_not_aborted` aborts and at once loads a fresh
frame, 50 times, and expects every fresh frame to be sent.
`test_an_abort_takes_back_the_frames_loaded_before_it_and_no_other` loads three frames on a bus
that nobody acknowledges, aborts, and loads a fourth. It expects exactly the three back as
aborted, and the fourth on the bus once there is an acknowledgement again. With the patch the
second test fails as well, because the fourth frame comes back aborted (`Expected 3 Was 2:an
outcome too early`). Both tests also run under ThreadSanitizer (`scripts/test-tsan.sh`). They
reach the window described under Fix only when the host happens to run the hardware thread at
the right moment: with the look at the commands left out of the loading loop, they failed in 3
of 30 runs in the review of phase 1 and in 1 of 30 in phase 8.
`test_a_frame_loaded_after_an_abort_in_the_middle_of_a_pass_is_not_aborted`, added in phase 8,
puts an abort and a fresh load into that window in every run. The test program is linked with
`-Wl,--wrap=posix_can_test_hold_before_take`, which stops the hardware thread at a hold point
that it reaches after its pass has taken the commands and right before it takes a request from
the ring ([posix_platform.h](../platform/posix/posix_platform.h)); in the node the hold point is
an empty function. The test failed in 30 of 30 runs with the look left out, in 30 of 30 with
the look moved ahead of the hold point and the take, as in the first version of the fix, and in
30 of 30 with the patch below.

**Evidence.** [failing
output](buglog/006-abort-took-back-frames-loaded-after-it/failing-output.txt), [patch that
re-creates the bug](buglog/006-abort-took-back-frames-loaded-after-it/reintroduce.patch). The
patch removes the comparison with the abort mark, so the abort empties the whole ring again.
The bug is in commit `a4039fa`. The failing output and the excerpt above cite the lines of
`tests/platform/test_posix_can.c` in `9b0b287`, the commit with the fix.

---

## 007 The receive task took fewer frames per tick than a full 1 Mbit/s bus delivers

**Found** 2026-11-16, in the review of phase 1. The reviewer flooded the node's bus at 1 Mbit/s
with the shortest frames there are, base-format data frames without data. Comparing what the
controller model delivered with what the driver took, a large part was lost to receive FIFO
overruns, whether or not a handler was registered for the identifier. With the bug put back,
the system test added with the fix loses 22.3 % and 18.4 % of the frames delivered in its
measurement window, one run for each of its two identifiers:

```
E           AssertionError: 9149 of 41113 frames delivered in the window lost to receive FIFO overruns (32.0 frames/ms offered, 20.6 received, bus busy 94%, largest wake-up lag of the hardware thread 10.1 ms; ticks dropped from the window's start to the end of the run 0, in the whole run 9; rx_batches_cut in the whole run 2287)
```

**Cause.** The receive task drains the controller's receive FIFO in batches of at most
`CAN_IO_RX_BATCH` frames per activation, so that its execution time per activation has a bound.
When a batch is full, it lets the other tasks run until the next tick and counts the cut
(`rx_batches_cut`); otherwise it waits for the next frame. The batch was 16 and the tick is
1 ms. A full 1 Mbit/s bus delivers up to 21.3 frames per millisecond: the shortest frame is 44
bits, plus the 3-bit intermission. While the task kept pace, taking frames as they came, the
batch did not matter. But once anything delayed it long enough for 16 frames to be waiting (at
full load, 0.75 ms: a tick handler, a lower-priority task in a critical section, the host), it
took 16 per tick from then on, the backlog grew by up to 5.3 frames every millisecond, and the
FIFO of 512 frames filled and overran for as long as the load lasted. The batch size had been
chosen without reference to the bit rate. At 500 kbit/s a full bus carries at most 10.6 frames
per millisecond, and at 1 Mbit/s frames with 8 data bytes come at most 9.0 per millisecond. Both
are below 16, which is why no earlier test had seen the bug.

**Fix.** `CAN_IO_RX_BATCH` is now 32 ([can_io.h](../app/can_io.h)). A compile-time check in
[can_io.c](../app/can_io.c) ties it to the tick rate and to `PLAT_CAN_MAX_BITRATE`, the highest
bit rate the controller can be configured for (now in
[plat_can.h](../platform/include/plat_can.h), and the limit of the node's `--bitrate`). One
batch per tick must cover the frames a full bus can deliver in a tick. The margin above 21.3
drains a backlog: up to 10.7 frames more than arrive, every tick.

**Regression test.**
`tests/system/test_node_errors.py::test_the_receive_path_keeps_up_with_a_full_bus_of_the_shortest_frames_at_1_mbit`
runs once for an identifier nobody handles and once for the ping. A tester offers 32 frames per
millisecond to a node at 1 Mbit/s until the test ends the node's run (SIGTERM, right after the
measurement window below). Every frame the model delivered must be accounted for exactly: taken
by the driver, lost to an overrun, or still in the FIFO at the end. The test makes the delay
that starts the overrun itself: 0.3 s into the load it stops the node for 10 ms (SIGSTOP), as a
busy host would. When the node runs again, the controller model delivers at once the 64 frames
that waited for the bus (its wire queue; the tester's frames beyond those are wire overruns). A
receive path that keeps up drains them in about 6 ms; one that takes 16 per tick falls behind.
Load and losses are then measured over the same 2 s window, 0.2 s after the stop. The model
must have delivered at least 16.8 frames per millisecond in the window, more than 16 per tick;
that is a timing tolerance, checked first, since a lighter load says nothing about the receive
path. At that rate a 16-per-tick path that stays behind for the whole window loses at least
4.8 % of the window's frames; the test allows 1 %. (It does not always stay behind: one of the
ten runs with the bug put back quoted below lost 4.7 %, with batches cut in 735 ticks of the run
instead of about 2300.)

A fixed node loses more than 1 % of the window, 337 frames or more, only when the host holds its
receive task up for at least 12.8 ms inside the window: the bus delivers at most 21.3 frames per
millisecond, and a hardware thread that the host did not run delivers at most the 64 of the wire
queue at once. While the task is held up, the kernel counts at most one tick (ticks are taken
on the thread of the running task, and the receive task outranks every other), so the tick
code's lag grows. The tick code makes up a lag of up to 6 ticks and gives up all but one tick
of a longer one, at least 6 at a time: all at once when the tick thread runs again, if the host
held it up too, or 6 every 6 ms while the hold-up lasts, if it did not. The part of a hold-up
in one piece inside the window is enough for at least one such give-up after the window began,
and the run cannot end before it is counted: the health task ends the run on a tick, and the
tick thread checks the lag, and gives up one longer than 6, right after each tick it raises.
The node reports the ticks given up so far in `can.status` (`ticks_dropped`), and the test
counts those from the window's start (its first `can.status`) to the end of the run (the
statistics), which it ends right after the window: a hold-up that overlaps the window's start
or end is in that span, the start-up and the test's own stop are not. The 1 % limit is a timing
tolerance in a run that dropped 6 ticks or more in that span, and was a plain assertion in one
that dropped fewer until phase 8 (see below).

A host that holds the task up in many short pieces was not covered then. One that runs it late
at every wake-up, after the next tick but before the one after it, costs it every other tick:
the kernel takes the tick that came meanwhile as soon as the task runs, the task was not waiting
for that tick, and after its batch it waits for the next one. No tick is missed and none is
given up, and the test called the losses a failure. On the development laptop on 2026-11-21, a
copy of the test made a host like that for the whole window (the receive task's thread made
`SCHED_IDLE` and put on one processor, the node's other threads kept off it, with a busy loop
there that pauses for 0.2 ms every 2 ms): the fixed node lost 7.7 to 10.3 % of the window in
six runs, with no tick dropped. Busy loops of the thread's own priority on its processor, one
or three, cost it nothing in six runs. Hold-ups in one piece made the same way, inside the
window or across its start, were all counted: 1.2 to 2.6 % lost with 24 to 74 ticks dropped in
the span, a timing miss in all six runs.

Since phase 8 such a host is covered too. The node counts the ticks by which its receive task woke
up late from its wait after a cut batch, `rx_ticks_missed` in `can.driver` of the statistics
([can_io.c](../app/can_io.c)): it reads the tick right before the wait of one tick and right after
it, and counts every tick beyond the one it waited for. Only the wake-up is measured. A batch or a
cycle handler that runs past a tick is the node's own slowness and counts nothing, and neither does
a host that holds the task up inside a batch rather than at its wake-up. On time, the task takes 32
frames a tick, 10.7 more than a full bus brings, so a receive path that keeps up loses frames only
in ticks without a batch: at most 21.3 for each one missed or given up in the span, and the 64 of
the wire queue on top. The test calls losses within that bound a timing miss as well. Any other loss
above 1 % stays a plain failure, whether the batch is too small for the bus (a 16-per-tick path
loses up to 5.3 frames in each tick it does take) or the work per frame too slow for it. The count
covers the whole run, start-up, the time before the window and the test's own stop included. That
can only make a loss a timing miss, never a failure, but it narrows the margin against a 16-per-tick
path that falls behind for part of the window only: the 4.7 % run above, about 1900 frames, is
covered by some 90 ticks missed anywhere in the run, where a host that runs the task on time misses
next to none.

What was shown, on the development laptop on 2026-12-06 under a load average of 4 to 29 from other
work. `scripts/buglog-verify.sh` still caught the entry: without the patch both runs passed (115 and
0 frames lost, 38 and 5 ticks missed); with it, the repetition of `test.sh` had a plain failure,
8682 of 40575 frames lost with no tick dropped in the span and 7 missed, a bound of 213. A copy of
the fixed node whose receive task, after the wait of each cut batch, spun until the kernel had
counted one more tick (a late wake-up as the task sees it, made in the node; one run of the
`SCHED_IDLE` host above, under this load, starved the thread for 500 ms, and the node's watchdog
stopped it) counted 1031 to 1218 missed ticks against 971 to 1211 cut batches and lost 6686 to 8948
frames of the window; the test's own runner exited with 75 all five times. In those runs the host
had also dropped 6 to 323 ticks in the span, so the dropped ticks alone made them timing misses; the
test's verdict for the same figures with none dropped, replayed against a fake node, is a timing
miss too, where the test before phase 8 failed. A copy whose handling took 40 us a frame (a batch of
32 then outlasts a tick) counted 78 missed ticks against 343 cut batches, where the review had
counted about 2 per cut batch with an earlier version of the count, from batch start to batch start;
replayed with its 11575 frames lost and no tick dropped, the verdict is a plain failure. Across
these runs, and copies of the test that only printed their load check where the load was too light
for the test to judge the window, the node with the batch put back at 16 counted 7 to 92 missed
ticks against 767 to 2495 cut batches, and the fixed node 5 to 91 against 38 to 685.

`test.sh` repeats a run that missed only timing tolerances once, as `scripts/test-system.sh`
does, and exits with 75 if the repetition misses only timing tolerances too;
`scripts/buglog-verify.sh` then reports the entry as inconclusive rather than caught or broken.
The failing output is from a run on an idle host: neither run dropped a tick in that span, and
both failed.

Three earlier versions of this test went wrong on one host or another. The first two relied on
the host to cause the first delay. The first counted the losses over the whole run against 2 %
of everything received; on GitHub's runner it passed with the bug put back, once for the ping
and once for both identifiers. The second measured the losses in the window and printed its
figures: on the runner the patched node lost only 5.1 % and 1.2 % of the window, with batches
cut in about half of the ticks (2060 and 1728 of about 4000), where the development laptop
showed 20 to 22 % and a cut in every tick. On the faster runner the task fell behind less often,
and the second figure was a hair above the 1 % limit. Stopping the node before the window took
the host out of that question.

The third version judged the window's losses by the ticks dropped in the whole run, against 23:
what a 24 ms hold-up gives up when it holds up the tick thread too. On the development laptop on
2026-11-21 that left the entry inconclusive in two `scripts/buglog-verify.sh` runs in a row. In
the second, the patched node lost 23 to 31 % of the window in all four runs, but those runs had
dropped 222 to 628 ticks, and the fixed node, which lost nothing, 99 and 182: every failure was
a timing miss. The whole-run count takes in the start-up and the test's own stop, neither of
which can cost the window a frame. And 23 was no bound for a hold-up that the tick thread runs
through, of which the tick code gives up 6 ticks at a time and makes up the rest (18 or 24 of a
24 ms hold-up), nor for the part inside the window of a hold-up that began before it. The node
now reports the count in `can.status`, and the test counts from the window's start against the
bound that holds for every hold-up in one piece, 6. It also ends the run right after the
window instead of letting the node run on to the end of its 4 s. A copy of the test that also
read `can.status` at the window's end showed why: in 20 runs with the bug put back, two of the
four runs that dropped ticks in the span had dropped all of them after the window (23 and 8);
with the run ended after the window, none of 40 runs, with and without the bug, dropped a tick
after it. On the laptop afterwards
(`pytest tests/system/test_node_errors.py -m timing -k keeps_up`, release preset, five times
with the bug put back and five without), the patched node lost 4.7 to 22.2 % of the window in
all ten runs, with no tick dropped in the span in nine of them (a plain failure) and 12 in one
(a timing miss); the fixed node lost nothing in all ten, and dropped no tick in the span.

**Evidence.** [failing output](buglog/007-receive-fifo-overran-at-1-mbit/failing-output.txt),
[patch that re-creates the bug](buglog/007-receive-fifo-overran-at-1-mbit/reintroduce.patch).
The patch sets the batch back to 16 and removes the compile-time check, which would otherwise
refuse that value. The verification runs the system test (`test.sh`). The bug is in commit
`a4039fa`. The failing output, saved again when the test changed, cites the lines of
`tests/system/test_node_errors.py` in `6884cae`.

---

## 008 A CAN transport that went away went unnoticed

**Found** 2026-11-16, in the review of phase 1. The reviewer deleted the node's SocketCAN
interface while the node ran, in a user and network namespace of its own. The node went on
reporting every frame as sent, logged nothing about the transport, and exited with status 0 at
the end of its run. Only the end-of-run statistics showed the failed sends. With the bug put
back, the system test added with the fix finds the node still running 10 s after its interface
was deleted:

```
E       AssertionError: assert 'still running 10 s after its interface was deleted' == 74
```

**Cause.** The hardware thread ignored what the transport's `send()` returned, and a `recv()`
that failed only ended the reading for that pass
([posix_can.c](../platform/posix/posix_can.c)). The backends counted refused sends, but nothing
looked at the count while the node ran: `can.status` did not report it, nothing was logged, and
the node had no way to stop when its bus was gone.

**Fix.** The backend counts a failed send or receive with its errno. The count is reported in
`can.status` (`transport_tx_failed`, `transport_rx_failed`). The failure is logged: the first
one at once, then at most one line a second with the number of failures since the last line. A
failure that means the interface is gone also stops the node in an orderly way: ENODEV, when
the interface is unregistered under the socket and the kernel unbinds it, or ENXIO, a send on
such a socket. The hardware thread sends SIGTERM to the process, as an operator would, and the
scheduler ends. The statistics are written with the reason (`transport_error`). The node prints
`fcn_node: the CAN transport <spec> went away: <reason>` and exits with status 74
(`POSIX_EXIT_CAN_TRANSPORT_LOST`, [posix_platform.h](../platform/posix/posix_platform.h)). An
interface that is only down (ENETDOWN) is logged and counted like any other failure and does
not stop the node: the socket stays bound, and it works again once the interface is up. The bus
model is left alone: a frame the transport refused has still been transmitted as far as the
model and the driver are concerned, and no bus fault is derived from a transport failure.

**Regression test.**
`tests/system/test_node_errors.py::test_a_transport_that_goes_away_stops_the_node_with_its_own_exit_status`.
In a user and network namespace of its own (`unshare -rn`), so that the machine's `vcan0` is
not touched, it creates a vcan interface, starts the node on it, and deletes it. It expects
exit status 74 within 10 s, the line on stderr, the two log lines, the counters and
`transport_error` in the statistics, and an error-active controller with no errors. Where the
namespace or the `vcan` module is not available, the test is skipped; `test.sh` counts that as
a failure, since a skipped test cannot show the bug. Next to it,
`test_an_interface_that_goes_down_and_up_again_does_not_stop_the_node` takes the interface down
for 2.5 s and expects the node to log the failures at most one line a second, send again once
the interface is up, and stop on SIGTERM with status 0 and no transport error.
`tests/platform/test_can_backend.c::test_a_send_and_a_receive_the_socket_refuses_are_counted_with_their_error`
checks the counting in the UDP backend.

**Evidence.** [failing output](buglog/008-lost-transport-went-unnoticed/failing-output.txt),
[patch that re-creates the bug](buglog/008-lost-transport-went-unnoticed/reintroduce.patch).
The patch makes the hardware thread's handler of transport failures return at once. The bug is
in commit `a4039fa`. The failing output cites the lines of `tests/system/test_node_errors.py` in
`9b0b287`, the commit with the fix.

---

## 009 The stack report left out the frame of the task function

**Found** 2026-11-16, in the review of phase 1. The reviewer added a 64 KiB buffer to the body
of `health_task` and ran the node:

```
$ fcn_node --can udp:39800 --duration-s 2 --stats-json ...
{"name": "health", ..., "stack_peak_bytes": 2264}
```

The unmodified node reports 2264 bytes as well. The task used more than 64 KiB, and the figure
did not move. The same buffer in a callee of the task function was reported (65552 bytes).
That is why the platform self-test, which burns its stack only in a callee, had passed.

**Cause.** `plat_task_enter()` took the origin of the measurement from its own frame
(`__builtin_frame_address(0)`) and counted the depth down from there. A task function
allocates its whole frame, its locals included, in its prologue, before its first statement
calls `plat_task_enter()`. That frame lies above the origin and was never counted. A buffer
declared in a task's body, the usual firmware pattern, was therefore invisible to the
measurement that later phases size stacks from.

**Fix.** The depth is counted from the top of the thread's stack, the high end of what
`pthread_getattr_np()` reports (`platform/posix/posix_stack.c`). Every frame of the thread is
now in the figure. That includes what the C library and the port keep above the task
function, which the report now gives separately as `start_bytes`: 4432 bytes for every task
whose task function calls `plat_task_enter()` (release build); the idle task, which registers
from its hook, reports 16 bytes more. The floor of the measurement rises accordingly, from 512
bytes to about 5 KiB (`platform/include/platform.h`, `plat_stack_info_t`). The report also
gives the stack each task was created with (`stack_size_bytes`), and the system test now
checks that what a task's own code used fits it.

**Regression test.** `plat_selftest stack` has a task with a 16 KiB buffer in its own task
function. It fails unless that task reports at least the buffer, and at least half the buffer
more than the task that uses nothing. It also checks that the tasks started the same way
report the same, non-zero `start_bytes`, and that what remains after subtracting it holds the
buffer. `tests/system/test_smoke.py` checks, for each application task, that its peak less its
start fits the stack it was created with, plus one signal frame.

**Evidence.** [failing output](buglog/009-task-frame-left-out-of-stack-depth/failing-output.txt),
[patch that re-creates the bug](buglog/009-task-frame-left-out-of-stack-depth/reintroduce.patch).
With the patch the body task is reported at 512 bytes, the floor. The bug is in commits
`7a347ab` to `a4039fa`.

---

## 010 The image found the files still locked by the bootloader it had replaced

**Found** 2026-11-21, Phase 4, by CI run 44956788218 on GitHub's ubuntu-24.04 runner (commit
`1bd6024`). In `scripts/test-system.sh` the functional run against the release build passed
(1038 tests) and so did the timing run (39). The run against the asan build failed 5 tests.
Each failed because the image that fcn_boot had just started found a file still locked:

```
FAILED tests/system/test_boot.py::test_without_a_retained_cell_the_image_gets_no_hand_off - AssertionError: node ended with 1
fcn_node: --flash-file .../flash.bin is in use by another process
FAILED tests/system/test_update.py::test_a_trial_that_fails_is_started_three_times_and_rolled_back_with_its_dtc[watchdog-11] - AssertionError: rolled-back ended with 1
fcn_node: --retained-file .../cell.bin is in use by another node
FAILED tests/system/test_update.py::test_a_trial_with_one_bit_flipped_is_rejected_and_never_started[payload] - AssertionError: node ended with 1
fcn_node: --retained-file .../cell.bin is in use by another node
FAILED tests/system/test_update_cuts.py::test_a_cut_anywhere_in_staging_leaves_the_confirmed_image_and_the_next_update_works - AssertionError: cut-2-0 ended with 1
fcn_node: --retained-file .../cut-2-0.cell is in use by another node
FAILED tests/system/test_update_cuts.py::test_a_cut_in_an_attempt_counts_against_the_trial_and_never_gives_it_a_fourth_start - AssertionError: run-0 ended with status 1, not a reset
payload crash: --retained-file .../cell.bin is in use by another node
========== 5 failed, 1033 passed, 39 deselected in 269.11s (0:04:29) ===========
```

fcn_boot itself had opened and locked the same files in each of these starts, so the lock the
image ran into was the one fcn_boot held before its exec. On the development laptop (WSL2) the
same tree had passed the asan functional run in each gate before the commit.

**Cause.** `1bd6024` (the fix of review finding r4-loader-1, a failed exec that left the
hand-off in the cell) made fcn_boot keep the flash and the cell open, mapped and locked up to
`fexecve()`. It left their release to the exec, because both descriptors are close-on-exec.
The same commit made the node and the test payloads open the cell first. A `flock` lock
belongs to the open file description, not to the descriptor. It goes with `flock(LOCK_UN)` or
with the last reference to the description, and a `MAP_SHARED` mapping is such a reference. The
exec closes the descriptor. The mapping goes only with the old memory map, when the last
reference to that map is dropped. Another process can hold such a reference at the moment of
the exec: the kernel takes one for each read of `/proc/<pid>/stat` or `/proc/<pid>/maps`.
Then the old map, its mappings and the locks outlive the exec until that process lets go, and
the image, already running, finds the files locked. When nothing else holds the map, the exec's
own release is the last one: the mappings and the descriptions go inside the `execve()` call,
before the image's first instruction, and the image always finds the files free. That is why
the laptop never showed it.

What held the reference on the runner is not known. The tests that failed read no `/proc` file
of the node or of fcn_boot. The reproduction below shows that a reader of those files is
enough, and that a reader of `/proc/<pid>/comm` (which takes no reference to the memory map)
is not.

**Reproduction** on the laptop (8 CPUs, kernel 6.6.87.2-microsoft-standard-WSL2). The asan
fcn_boot was started 2000 times in a row, with `ASAN_OPTIONS` as `scripts/test-system.sh` sets
them. Each time it started the crash payload, the confirmed image in slot A of its flash, which
opens the cell first and ends with 13. The reader was a small C program. It found every
fcn_boot process in `/proc` and read the given files of it in a tight loop until a little after
its exec. Starts in which the image found a file still locked:

| fcn_boot | Other load | Before the fix | With the fix |
|---|---|---|---|
| asan | none | 0 of 2000 | |
| asan | a busy loop on each of the 8 CPUs | 0 of 2000 | |
| asan | reader of `stat` and `maps` | 120 of 2000 | 0 of 2000 |
| asan | reader of `stat` only | 40 of 2000 | 0 of 2000 |
| asan | reader of `comm` only | 0 of 2000 | |
| release | reader of `stat` and `maps` | 23 of 2000 | 0 of 2000 |

Three earlier runs of the asan fcn_boot before the fix, whose failures were not yet sorted by
which program found the lock, had 87 of 2000 (reader of `stat` and `maps`), 34 of 2000 (`stat`
only) and 97 of 2000 (`maps` only).

The same holds without chance. `fcn_boot_held` (the regression test below) holds fcn_boot's
old memory map past the exec every time, through a process that shares the map and had, then,
no descriptor of either file, only the map's two shared mappings (since phase 8 it keeps
fcn_boot's descriptors as well: the regression test below). Started 500 times on the crash
payload (release build), it failed all 500 starts with the jump of `1bd6024` (`boot_main.c`
without the two releases) and none with the fix.

**Fix.** fcn_boot releases both locks with `flock(LOCK_UN)` directly before `fexecve()`
(`posix_flash_unlock()`, `posix_retained_unlock()`). `LOCK_UN` removes the description's lock
at once, whatever else still refers to the description. It keeps the descriptors (still
close-on-exec) and the mappings. If the exec fails, it takes the cell's lock back without
waiting (`posix_retained_relock()`) before it takes the hand-off back through the mapping.
While the lock is released, `posix_retained` writes nothing into the cell. If another process
has locked the cell in the meantime, fcn_boot writes nothing into it, says that the hand-off
could not be taken back, and ends with 42 as before. Every other program opens and closes the
files as it did.

The window this leaves runs from the release until the image has opened and locked the files
itself. Another program started on the same files at that moment could take one. The image
then fails to open it, as before `1bd6024`, and a hand-off left in a cell that another program
opens is the case described in [plat_retained.h](../platform/include/plat_retained.h) and
[update.md](update.md#the-hand-off) (THE REMAINING WINDOW). This is host only: two programs
started on one cell at the same moment, where a target has one reset vector.

The alternative was to hand the locked descriptors to the image: fcn_boot would clear
close-on-exec, and the image would take the files from descriptors named on its command line
instead of opening them again. That leaves no window at all, but every image (the node and
both payloads) would need a second way into each file, with its own checks, and the image's
command line would change. It would remove a window that only two programs started on one cell
at the same moment can reach. The explicit release costs two calls and keeps the interface.

The fix does not cover a lock held by an image that ends without closing the files: a reset
or a power cut, which end with `_exit()` (`plat_reset()`, the test payloads), or SIGKILL. That
lock also goes only with the image's memory map. (The node's orderly end unmaps and closes
both files itself before it exits.) In the release loop with the reader, 6 of the 2000 starts
found the cell still locked by the payload that had just ended: `fcn_boot: --retained-file ...
is in use by another node`. That was before the fix and again with it. No CI run has shown
this so far. (A later one did, and since [012](#012-the-next-start-found-the-files-still-locked-by-the-run-that-had-just-ended)
a reset, a power cut and the payloads release their locks themselves before they exit; a
killed process cannot.)

In a second run of the same loop on the fixed code the image never found a file still locked
by fcn_boot: 3000 starts (asan, reader of `stat` and `maps`), 2000 (asan, `stat` only) and 2000
(release, `stat` and `maps`); in the last, 4 starts found the cell still locked by the payload
that had just ended. The same loop on `1bd6024`, run right after it as a control (asan, `stat`
and `maps`), had the image find the cell locked in 53 of 1000 starts, and fcn_boot after the
payload's end in 1.

**Regression test.** Four platform tests and a system test, none of which depends on the host's
timing:
- `tests/platform/test_posix_retained.c`:
  - `test_a_mapping_keeps_the_lock_after_its_descriptor_is_closed` shows the kernel's side. A
    forked process cannot lock the file while a mapping of a closed descriptor exists, and can
    after the `munmap`.
  - `test_a_lock_released_while_the_cell_stays_open_lets_another_process_take_it` checks the
    release. With the cell still open and mapped, so that its description exists as after the
    exec on CI, a forked process cannot lock the file before `posix_retained_unlock()` and can
    after it. Nothing is written into the cell while the lock is released.
  - `test_the_lock_comes_back_only_while_nobody_else_holds_the_cell` checks the retake. It
    succeeds when nobody else took the cell. It fails while a forked process holds the cell,
    and then the clear, a reset and a new hand-off leave the file unchanged. It succeeds again
    once that process has ended.
- `tests/platform/test_posix_flash.c`:
  `test_a_lock_released_while_the_file_stays_open_lets_another_process_take_it` checks the
  release for the flash.
- `tests/system/test_boot.py`:
  `test_the_image_locks_both_files_while_the_bootloaders_old_memory_map_lives_on` checks that
  fcn_boot itself releases both locks before its exec. The platform tests call the release
  functions directly, so they pass whether or not `boot_main.c` calls them. Here the node is
  started through `fcn_boot_held` ([tests/tools/boot_held.c](../tests/tools/boot_held.c)):
  `boot_main.c` linked with `-Wl,--wrap=fexecve`, whose exec first starts a process that
  shares fcn_boot's memory map (`clone()` with `CLONE_VM`) and holds it until the image has
  ended. That is what a reader of `/proc/<pid>/stat` does by chance for a moment, here every
  time: the old map's mappings of the flash and the cell outlive the exec. The node then has
  to lock the cell and the flash and run to the end of its `--duration-s 1`. Since phase 8
  the mappings go through open file descriptions that are never locked ([012](#012-the-next-start-found-the-files-still-locked-by-the-run-that-had-just-ended)),
  so the old map no longer holds a locked description, and the holder also keeps its copies of
  fcn_boot's descriptors of regular files, the flash and the cell among them, as a reader of
  fcn_boot's `/proc/<pid>/fd` or `/proc/<pid>/fdinfo` does by chance for a moment: the
  descriptions fcn_boot locked outlive the exec, and the test still fails without the
  release.

`tests/system/test_boot.py::test_an_image_that_cannot_be_started_leaves_no_hand_off_behind`
still covers a failed exec end to end: the lock is taken back and the hand-off is gone.

**Evidence.** [failing output](buglog/010-image-found-files-still-locked/failing-output.txt),
[patch that re-creates the bug](buglog/010-image-found-files-still-locked/reintroduce.patch).
The patch takes the `flock(LOCK_UN)` out of `posix_retained_unlock()` and
`posix_flash_unlock()`, so that the locks go only with the last reference to their
descriptions, as in `1bd6024`. The bug is in commit `1bd6024`. The failing output cites the
lines of the tests in `ad7937d`, the commit with the fix.

---

## 011 A tick made up for a late one kept the count a tick ahead of the clock

**Found** 2026-11-22, in the verification of phase 6, by the node_timing bench
([bench/node_timing.py](../bench/node_timing.py)). Its host-only trace stamps every release of
a periodic task against the moment its tick was due (tick k at the base + (k − 1) periods, the
base posix_tick.c records with `posix_trace_tick_base()`). On an idle machine it found sensor
jobs released before their tick was due; docs/measurements.md at `326f7fe` gives the
verifier's rehearsals: 2 % to 43 % of the sensor jobs of a 24 s run, and 95 of the 98 jobs of
one quick download window, whose median start lateness was −0.84 ms. The same rehearsal on
`326f7fe` for this entry (release build, 1-minute load 0.01 at its start; the lines are cut
after the figures of the start after release):

```
$ python bench/node_timing.py --no-build --transport socketcan --seconds 24 --downloads 1 --control-seconds 12 --out <dir>
socketcan idle     sensor start lateness p50 48.733 us max 1240.321 us (n 2299, 7 released before due), after release p50 0.568 us max 498.497 us; ...
socketcan flood    sensor start lateness p50 27.996 us max 885.24 us (n 2299, 654 released before due), after release p50 0.221 us max 150.535 us; ...
socketcan download sensor start lateness p50 29.304 us max 1064.023 us (n 2289, 366 released before due), after release p50 0.273 us max 206.632 us; ...
```

The three runs made up 2, 23 and 23 ticks (`tick.catch_ups` of the node's statistics) and
dropped none. In a quick run (`--quick`) just before it, the UDP flood run had 153 of its 299
sensor jobs released early, at a median start lateness of −866 µs, after a single tick made up.

**Cause.** The port's tick thread raises a tick by sending SIGALRM to the thread of the task
that is running, then calls `usleep()`, which posix_tick.c wraps. A tick sent to a thread whose
task is being switched out is not lost: it stays pending on that thread, whose signals the port
blocks while the task is switched out, until the task runs again. When that is more than a
period later, the wrapper cannot tell the tick from a lost one. Right after each raise it
compares the ticks the kernel has taken (the tick hook's count, `posix_tick_taken()`, see
[003](#003-a-suspended-scheduler-made-the-tick-run-fast-and-then-stand-still)) with the ticks
due; it finds two missing, the late one and the one just raised, and makes one up with a
replacement 100 µs later. When the task runs again it takes the late tick as well, and the
kernel holds one tick more than the clock: a task waiting for a tick is released up to a period
before that tick was due.

The wrapper was meant to give that tick back. On its next call it slept to
`max(counted, expected)` periods from the base, a period longer when the count was ahead. But
it read the count right after the port had raised a tick, and the tick just raised is almost
never taken by then: the tick thread reads the count as soon as `pthread_kill()` returns,
while the target thread has yet to be woken or interrupted to run the signal handler. A count
one ahead whose last raise is still on its way reads the same as a count on time whose last
raise was taken (`counted == expected`). The give-back worked only when the target thread
happened to take the new tick before the tick thread read the count. Counters added to HEAD's
wrapper in a scratch copy showed it on the laptop, in a 24 s node_timing rehearsal on UDP
(release build):

- In the idle run the wrapper slept to a boundary 24,002 times (the calls that made no tick up).
  The count read right after the raise was one below the ticks due at 21,554 of them, the count
  on time with the raise still on its way, and on the ticks due at 2,447.
- The count read again at the following tick boundary (a period after the raise) was one tick
  ahead at 2,439 boundaries, all in one stretch of 2,439 in a row (2.4 s). In the 2,439 calls
  that followed those boundaries, the read right after the raise showed the count on the ticks
  due 2,438 times (one ahead, with the raise still on its way) and above them once, the
  give-back's condition; that ended the stretch.
- The run made up 8 ticks, and node_timing counted 244 of its 2,299 sensor jobs released before
  their tick was due.
- Over the four runs of that rehearsal (idle, flood, download, control: 84,011 such calls), the
  tick just raised had been taken before the read in at most 58: the 52 reads on the ticks due
  that did not follow a boundary with the count ahead, the one read above them, and the reads
  after the 5 boundaries at which the count was one behind.

So the count stayed one ahead until one of those rare reads, or until a tick was lost and
not made up. No test before phase 6 compared releases with the grid of the wall clock: the
tick tests measure the long-run period and the count against the clock over seconds, which one
tick too many moves by one tick.

**Fix.** The give-back is now decided where the count is settled: at the boundary of the next
tick, after the sleep and before the port raises that tick. By then the tick raised before has
had a whole period to be taken. If the kernel already holds the tick about to be raised, the
wrapper skips the raise and sleeps to the next boundary, where it asks again (the node's
statistics count the skips as `tick.give_backs`). A tick made up for a late one is therefore
given back at the first boundary after the late one is taken: the count is one ahead for less
than a period, and a task released in that time is released less than a period early. (Two late
ticks taken in the same period put it two ahead, and the second is given back at the boundary
after.) A skip moves no base and is no dropped tick, so the trace's grid stays as it was. The
decisions are now pure functions ([posix_tick_plan.c](../platform/posix/posix_tick_plan.c): no
kernel, no clock read, no sleep) that `__wrap_usleep()` carries out, so that a unit test can
play any order of events through them. Stock mode is unchanged: it returns to the port's own
`usleep()` before the plan is asked.

The catch-up stays as it was: a tick still missing a period after its raise is made up at once,
100 µs apart, up to 6 (`POSIX_TICK_MAX_CATCH_UP_TICKS`), and a longer lag is given up and moves
the base. Waiting before making a tick up would not tell a lost tick from a late one, because a
late tick stays pending for as long as its task is switched out, and it would delay every
release after a tick that was really lost. The read right after a raise keeps its own blind
spot, the mirror of this bug's: a lost tick goes unseen while the raises after it are taken
before the read, and is made up after the first raise that is not (the counters above: at most
58 of 84,011 raises taken before the read). The unit test below pins that bound.

**Regression test.** Two tests, of which the first does not depend on the host's timing:
- `tests/platform/test_posix_tick_plan.c` plays a model of the tick thread and the kernel
  through the plan. The model decides for each raise whether the kernel takes it before the
  plan reads the count, after that read, late (pending on a switched-out thread for a given
  time) or never (merged with a pending one), and the test judges every tick against the grid.
  In the case of this bug, raise 100 is taken 1.1 to 6 periods late (in steps of 0.05, so that
  it lands at every phase of a period) and every other raise just after the plan's read. The
  test requires that only the late tick be taken before it was due, that the count be back on
  the grid within a period and the tick thread's wake-up, and that one tick be made up and one
  given back. Other cases: ticks on time, a lost tick, a tick late by less than a period, raises
  taken before the read, two late ticks at once, a suspended scheduler, the tick thread stalled
  within and beyond the limit, the task threads stalled beyond it, a lost tick among raises
  taken before the read (one tick behind until the first raise taken after it, then made up),
  and 300 random orders of events with fixed seeds (each raise lost, late by 0.2 to 6.2
  periods, taken before or after the read, and a stall of the tick thread of up to 12 periods),
  in which no more ticks may be early than were late, no more given back than made up, and the
  count has to end on the grid. In every case the model fails a plan that stops the tick,
  sleeps to no later boundary or moves its grid without a dropped tick. With HEAD's give-back
  put back it fails: 101 ticks early, from the late one to the end of the modelled run. It
  fails as well with a check at the boundary that never fires, one that fires on a count on
  time, one that fires only on a count two ahead, a give-back read right after the raise that
  takes `counted == expected` for ahead, and a give-back that moves the grid instead of
  skipping the raise (that one stops the tick).
- `plat_selftest tick-late 50` (CTest `platform_tick_late`, labelled timing) does the same on
  the real port, 50 rounds. A task waits in a critical section until the tick is pending on its
  thread, then wakes a higher-priority task from inside it, which runs for 3.5 ms while the
  locked tick makes up the pending tick; when the first task leaves its critical section it
  takes the late tick and watches the tick count against the grid for 6 ms. Two ticks reached
  before they were due, in a row, fail the test; that does not depend on how promptly the host
  runs the threads, since a raise the host delays is late, not early. Whether the late tick is
  made up at all does: fewer than a quarter of the rounds with an early tick is status 75. Ten
  runs each on the laptop (release build, idle): with HEAD's give-back put back, all 10 failed
  (7 ticks early in a row in each of the 50 rounds; 321 to 345 early ticks a run; 6 to 11 ticks
  made up, and 5 to 10 given back by the old give-back, which the patch counts too); with the
  fix, all 10 passed (one early tick in each of the 50 rounds, the late one; the earliest of a
  run 370 to 433 µs before it was due; 50 or 51 ticks made up and 50 given back per run).
  It is also the one test of `__wrap_usleep()`'s own loop, which the unit test plays with a
  model of its own: a posix_tick.c that no longer asks the plan at the boundary passes the unit
  test, and failed this one in 10 of 10 runs (early ticks in a row in all 50 rounds of each).

A node_timing rehearsal, `python bench/node_timing.py --no-build --seconds 24 --downloads 1
--control-seconds 12 --out <dir>` (both transports), run on the release build of `326f7fe` and
then on the fix, one after the other on the idle laptop (1-minute load 0.52 and 0.49 at their
starts). Sensor jobs released before their tick was due, and the ticks the node made up, gave
back and dropped in each run:

| Transport | Condition | Before the fix: early | made up | With the fix: early | made up | given back | dropped |
|---|---|---|---|---|---|---|---|
| socketcan | idle | 0 of 2299 | 1 | 0 of 2299 | 6 | 2 | 0 |
| socketcan | flood | 0 of 2299 | 2 | 0 of 2299 | 2 | 2 | 0 |
| socketcan | download | 1268 of 2288 | 14 | 0 of 2329 | 6 | 6 | 0 |
| udp | idle | 0 of 2299 | 7 | 0 of 2299 | 2 | 2 | 0 |
| udp | flood | 109 of 2299 | 3 | 0 of 2299 | 4 | 3 | 0 |
| udp | download | 145 of 2288 | 1 | 0 of 2328 | 11 | 6 | 8 |

Before the fix, the socketcan download run's median sensor start lateness was −941 µs; with it,
34 µs. No run before the fix dropped a tick. The run with the fix that did had one stretch in
which the idle task was running, the trace recorded no switch for 8.4 ms and the tick count did
not move: the host did not run the idle task's thread, the replacements raised meanwhile merged
on it, and the lag beyond 6 ticks was given up, by the drop path this fix leaves as it was.
Dropped ticks on an idle machine are a separate, open matter.

**Evidence.** [failing output](buglog/011-made-up-tick-one-too-many/failing-output.txt),
[patch that re-creates the bug](buglog/011-made-up-tick-one-too-many/reintroduce.patch). The
patch puts HEAD's give-back into posix_tick_plan.c: the sleep after a raise goes to the boundary
of `max(counted, expected) + 1`, and the check at the boundary is taken out. The verification
runs both tests against it. The bug is in commits `7a347ab` to `972fb22`. The failing output
cites the lines of `tests/platform/test_posix_tick_plan.c` in `7de1f51`, the commit with the
fix.

---

## 012 The next start found the files still locked by the run that had just ended

**Found** 2026-11-23 by CI run 45128453578 on GitHub's ubuntu-24.04 runner (commit `7de1f51`).
In `scripts/test-system.sh` the functional run against the release build passed (1413 tests) and
so did the timing run (46). The run against the asan build failed 3 tests. Each failed at
`fcn_flash info`, which the test starts as soon as `fcn_flash stage --flash-cut` has ended with
status 12, the simulated power cut, on the same flash file:

```
FAILED tests/python/test_flash_decoder.py::test_both_readings_agree_after_a_cut_at_every_operation_of_an_update[0] - AssertionError: fcn_flash ('info', '--flash-file', PosixPath('.../cut-10.bin')): 1
  fcn_flash: --flash-file .../cut-10.bin is in use by another process
FAILED tests/python/test_flash_decoder.py::test_both_readings_agree_after_a_cut_at_every_operation_of_an_update[1] - AssertionError: fcn_flash ('info', '--flash-file', PosixPath('.../cut-3.bin')): 1
  fcn_flash: --flash-file .../cut-3.bin is in use by another process
FAILED tests/system/test_update_cuts.py::test_a_cut_anywhere_in_staging_leaves_the_confirmed_image_and_the_next_update_works - AssertionError: fcn_flash ('info', '--flash-file', PosixPath('.../cut-424-733124982.bin')): 1
fcn_flash: --flash-file .../cut-424-733124982.bin is in use by another process
========== 3 failed, 1410 passed, 46 deselected in 636.44s (0:10:36) ===========
```

Each of the three files had been locked by one process only, the `fcn_flash stage` that had just
ended. The tests have nothing to do with the change of `7de1f51` (the locked tick,
[011](#011-a-tick-made-up-for-a-late-one-kept-the-count-a-tick-ahead-of-the-clock)).

**Cause.** It is the fault of
[010](#010-the-image-found-the-files-still-locked-by-the-bootloader-it-had-replaced) at the
other way out of a process. A `flock` lock belongs to the open file description. The
`MAP_SHARED` mapping of the file refers to that description as the descriptor does, and the
mapping goes only with the process's memory map, when the last reference to the map is dropped.
Another process can hold such a reference for a moment after the process has exited: the kernel
takes one for each read of `/proc/<pid>/stat` or `/proc/<pid>/maps`. The exit is then complete
for the parent, which has the status and starts the next program, while the map, its mappings,
the descriptions and the locks still exist. The next program ends at its first open with "in
use".

Entry 010 fixed this for fcn_boot's exec with an explicit `flock(LOCK_UN)` and named the ends
as not covered: "a lock held by an image that ends without closing the files: a reset or a power
cut, which end with `_exit()`". Its reproduction loop had fcn_boot find the cell still locked
by the payload that had just ended in 6 of 2000 starts. Every end that did not close the files
left its locks to the kernel, the retained cell's since `934df0f` (phase 3) and the flash
file's since `de16113` (phase 4):

- the power cut without a kernel (`end_without_kernel()` in posix_flash.c): fcn_flash and
  fcn_boot with `--flash-cut`, the three failures of this run;
- `plat_reset()`: every reset of the node (the watchdog, a tester's ECUReset, an assertion, a
  stack overflow, a failed allocation, a power cut in the flash task), from whichever thread;
- the shutdown guard (posix_log.c, status 70);
- the test payloads: their `_exit()` after they recorded the reset, and their return from
  `main()` with the cell still open when the log cannot be opened.

The orderly ends unmapped and closed the files first. That removes the lock unless another
process maps the file too, and a process forked while the file was mapped does. The platform
tests fork such processes to try the lock from outside, so their own closes depended on how soon
a forked child's memory map was gone.

As in 010, what read the `/proc` files on the runner is not known. An ASan process has a large
memory map, which takes long to read and to take down, and the asan run is where both entries
showed.

**Reproduction** on the laptop (8 CPUs, kernel 6.6.87.2-microsoft-standard-WSL2), with the
reader of entry 010: a small C program that finds every fcn_flash process in `/proc` and reads
its `maps` and `stat` in a tight loop until the process is gone. The asan fcn_flash staged an
image with `--flash-cut 3:<seed>` on a copy of a factory flash, which ends with 12, and the asan
`fcn_flash info` was started on the same file at once, with `ASAN_OPTIONS` as
`scripts/test-system.sh` sets them. Runs in which `fcn_flash info` found the file "in use":

| Reader | Other load | `7de1f51` | With the fix |
|---|---|---|---|
| `stat` and `maps` | none | 0 of 2000 | |
| `stat` and `maps` | a busy loop on each of the 8 CPUs | 3 of 4000 | 0 of 4000 |

The loaded loop was run twice on each tree, 2000 runs each, alternating: 1 and 2 on `7de1f51`,
0 and 0 with the fix. The reader alone did not show it in these runs. Unlike the image after
fcn_boot's exec in 010, the next program is a new process that has to be started before it
reaches its open, which presumably gives the reader the time to let go; with every CPU busy the
reader is held up now and then while it holds its reference.

A second campaign of the same loop, for the review of the fix, ran on the HEAD before it
(`facab85`, whose platform code is `7de1f51`'s) and on the final fix. With the reader alone,
`fcn_flash info` found the file "in use" in 1 of 2000 runs before the fix, so load is not
needed for it. With a busy loop on each CPU as well, two rounds of 2000 on each tree,
alternating: 3 and 0 before the fix, 0 and 0 with it.

The same without chance, as in 010. The held variants of the programs (the regression test
below) keep the ended program's memory map alive every time, through a process that shares the
map and has no descriptor of either file. With the releases taken out of the fixed tree again
(the patch below, release build), each of the eight system tests of an end that left its lock
to the kernel failed in 200 of 200 runs, every time at a file "in use"; with the fix each
passed in 200 of 200.

**Fix.** A process releases its locks itself at every end it controls, with `flock(LOCK_UN)`,
after its last write through the mapping and directly before it ends:

- `end_without_kernel()` (posix_flash.c) calls `posix_retained_unlock()` and
  `posix_flash_unlock()` before `_exit(12)`.
- `plat_reset()` and the shutdown guard end through one function of posix_lifecycle.c,
  `release_and_exit()`, which calls the two unlocks before `_exit()`: after the reset is
  recorded in the cell, the log written out and, in coverage builds, the counters dumped. The
  guard used to call `_exit(70)` on its own; it now takes the same claim as a reset
  (`posix_end_process()`), so that one context ends the process and writes the cell.
- The test payloads call `posix_retained_unlock()` before their `_exit()`, and close the cell
  before they return 1.
- `posix_flash_close()` and `posix_retained_close()`, the orderly ends, call `flock(LOCK_UN)`
  after the unmap instead of leaving the lock to the close of the descriptor, so that they
  release it whatever else maps the file.

Nothing may change a file once its lock is released, because another process may hold it from
then on. For the cell that was true already: `posix_retained` writes nothing while the lock is
released, and the reset is recorded before the unlock. For the flash it was not. A reset from
the hardware watchdog's thread, and the shutdown guard, stop no task before the exit does, and
a task in the middle of an update goes on programming until then. So `posix_flash_unlock()`
now gives the file up in two steps: it first replaces the shared mapping, at its address and in
one step (`mmap` with `MAP_FIXED`), by a private copy-on-write mapping of the same file, and
only then removes the lock. A store made after that changes the process's own copy. If the
mapping cannot be replaced, the lock is kept and goes with the memory map, as before the fix.
The same function serves fcn_boot before its exec.

"In use" stays an immediate refusal. The opener does not wait or try again: a second live
process on the same file is a real conflict, and a start that waited would hide it.

No fix in the program covers an end the program does not control: SIGKILL, a signal's default
action, a sanitizer's abort. No code of the process runs there, and its lock goes with its
memory map. A sanitizer report or a crash fails its test anyway. One test kills a program on
purpose and opens its file again at once:
`tests/system/test_retained.py::test_a_killed_node_leaves_a_power_on` (SIGKILL, then a node on
the same cell). That test now waits after the kill until the cell's lock can be taken
(`wait_until_free()`): the bench that pulled the plug waits for the kernel, as it would wait for
a supply to be gone, and the node itself never waits. A loop of that sequence on the fix (the
asan node killed once its log had its first lines, then a node on the same cell at once, the
reader on every fcn_node process) did not show the lock here: 0 of 500 starts with the reader
alone and 0 of 500 with a busy loop on each CPU as well, in each of two runs of the loop.
Nothing of a killed process runs, so the mechanism above is open to it all the same.
bench/power_loss.py, which starts a board again after ends of every kind, makes a start that
finds a file "in use" again and counts it (`lock_retries`); since this fix only a killed run
can make it count.

(A later loop did show it, in phase 8: the watchdog payload started through the release
fcn_boot, killed with SIGKILL once its log line was written, and fcn_boot started again at once,
with a reader of the killed process's `/proc/<pid>/stat` and `maps`: the cell "in use" in 33 of
3000 starts. Since then the cell and the flash file are mapped through a second open file
description of each, opened for the mapping and never locked (`posix_file_open_for_mapping()`,
[platform/posix/posix_file.h](../platform/posix/posix_file.h)), so that the locked description
has no reference but its descriptor, which the kernel closes at the exit before the exit can be
seen; the same loop then found it in use in 0 of 3000 starts.
`tests/platform/test_posix_flash.c::test_a_killed_process_leaves_both_files_free_while_mappings_of_them_outlive_it`
kills a child that has both files open while a keeper keeps its mappings only
(`map_keeper_fork_mappings()`). A process that reads the killed process's `/proc/<pid>/fd` or
`/proc/<pid>/fdinfo` still holds the locked description itself for a moment: in a kernel
experiment of the same phase, a child that locked a file, mapped it through a second
description and was killed left its lock behind, when its parent tried the lock right after
`waitpid()`, in 3, 4, 0 and 2 of 3000 kills in four runs with a reader of the child's `fdinfo`,
and in 0 of 3000 in each of four runs with a reader of its `stat` and `maps`. That is why
`tests/system/test_retained.py::test_a_killed_node_leaves_a_power_on` still waits after its kill
(`wait_until_free()`), why the releases of this fix stay, and why the regression tests below
hold the program's descriptors since phase 8.)

**Regression test.** Platform tests and a system test, none of which depends on the host's
timing. The platform tests use a keeper
([tests/platform/map_keeper.h](../tests/platform/map_keeper.h)): a process forked by the
program under test once its files are mapped. It has the mappings too, and so keeps the open
file descriptions that the program locked alive after the program has ended, until the test
lets it go. (Since phase 8 the mappings go through descriptions that are never locked, so the
keeper of these tests, `map_keeper_fork()`, also keeps its copies of the program's descriptors
of regular files, as a reader of the program's `/proc/<pid>/fd` or `/proc/<pid>/fdinfo` does
for a moment, and closes every other descriptor. Until then it closed every descriptor, and the
mappings held the locked descriptions.)

- `tests/platform/test_posix_flash.c`:
  - `test_a_cut_leaves_both_files_free_while_mappings_of_them_outlive_the_process`: a child
    opens a retained cell and the flash, forks a keeper, and ends at a power cut with 12. Once
    the test has seen that exit, another process must be able to lock each file, and the test
    opens both. Cuts in the first, a middle and the last write of the script.
  - `test_the_close_frees_the_file_while_another_process_still_maps_it`: the same for
    `posix_flash_close()`.
  - `test_nothing_stored_after_the_file_is_given_up_reaches_the_file`: after
    `posix_flash_unlock()` a program and an erase work on the device as before and leave the
    file as it was at the unlock. This one tests the new rule and not the missing release: it
    fails with `7de1f51`'s `posix_flash_unlock()`, which left the mapping shared, and passes
    with the patch below.
- `tests/platform/test_posix_retained.c`:
  `test_the_close_frees_the_cell_while_another_process_still_maps_it`, for
  `posix_retained_close()`.
- The self-tests that reset real FreeRTOS programs now leave a keeper behind each child, and
  the next start follows at once: `wdg_selftest retained` (CTest `platform_retained_resets`:
  `plat_reset()` from a task with six reasons, and two orderly ends, eight starts one after
  the other), `wdg_selftest watchdog-cause` (`platform_retained_watchdog`: the reset from the
  watchdog's thread) and `flash_selftest task-cut` (`platform_flash_task_cut_*`: the power cut
  in a task, then the cell and the flash opened by the parent).
- `flash_selftest end-while-writing watchdog` and `guard` (CTest
  `platform_flash_end_while_writing_*`) end a run from outside the scheduler while a task
  programs the flash, a unit every tick or two: by the hardware watchdog (`plat_reset()` from
  the watchdog's thread, status 11) and by the shutdown guard (status 70), an end that nothing
  outside a program can provoke. Neither stops the task before the exit does. The self-test is
  linked with `-Wl,--wrap=_exit`, and its `_exit()` holds the end open at the point
  `release_and_exit()` has reached, the locks released: it reads the flash file, waits until
  the task has completed eight more programs, and reads it again. A file that changed ends the
  child with 81 instead of the end's status. Its `flock()` (`--wrap=flock`) looks into
  `/proc/self/maps` when the flash file's lock is removed: the mapping of the file has to be
  the private one by then (else 85), the order `posix_flash_unlock()` keeps. The parent then
  opens the cell and the flash at once, while a keeper has the child's mappings. This is the
  test of the guard's end with both files open, and of the mapping replaced under a task that
  stores through it.
- `tests/system/test_held_ends.py` runs the programs themselves. `fcn_flash_held`,
  `fcn_boot_held`, `fcn_node_held` and `fcn_payload_crash_held` are the programs' own sources
  linked with `-Wl,--wrap=_exit` and [tests/tools/exit_held.c](../tests/tools/exit_held.c): an
  `_exit()`, and through `atexit()` an `exit()` or a return from `main()`, first starts a
  process that shares the program's memory map (`clone()` with `CLONE_VM`), closes every
  descriptor of the two files and holds the map until the test ends it; no time limit ends
  the hold (the holder waits for as long as the test has the FIFO open). That is what a reader
  of `/proc/<pid>/stat` does by chance for a moment, here every time. (Since phase 8 the holder
  keeps its copies of the program's descriptors of regular files instead of closing them
  ([tests/tools/held_files.h](../tests/tools/held_files.h)), as a reader of `/proc/<pid>/fdinfo`
  does, because the mappings no longer refer to the locked descriptions.) The test learns the
  holder's process id from a FIFO, starts the next program at once, and checks afterwards that
  the holder was still there. Eight tests are of ends that left a lock to the kernel:
  `fcn_flash info` after a cut in `fcn_flash stage` (cuts 3 and 10, the two of
  test_flash_decoder.py that failed on CI); `fcn_flash info` and the next start through
  fcn_boot after a reset of the node by its watchdog (from the watchdog's thread), by a
  tester's ECUReset (from a task) and by a power cut in the confirm of a trial (from the flash
  task), and after a power cut in fcn_boot; the next start after the crash payload's end and
  after its start-up error. Three more are of ends that close the files in order (fcn_boot's
  exit statuses 40 and 42, the node's orderly end); they pass with and without the bug and
  fail for an end that forgets a close.

Each new or changed test in a loop on the laptop (release build): with the releases taken out
of the fixed tree again (the patch below) and with the fix. Runs that failed:

| Test | Runs | Releases taken out | With the fix |
|---|---|---|---|
| test_held_ends.py: each of the eight tests of an end that left its lock to the kernel | 200 | 200 | 0 |
| test_held_ends.py: each of the three tests of an end that closes in order | 200 | 0 | 0 |
| test_posix_flash: the cut with a keeper and the close with a keeper, each | 200 | 200 | 0 |
| test_posix_retained: the close with a keeper | 200 | 200 | 0 |
| `wdg_selftest retained` and `wdg_selftest watchdog-cause 100`, each | 200 | 200 | 0 |
| `flash_selftest task-cut` with the cuts 1:5, 6:77, 10:4242 and 11:1 (past the script's end: the closes), each | 200 | 200 | 0 |
| `flash_selftest end-while-writing watchdog` and `guard`, each | 200 | 200 | 0 |

Since phase 8, with the keepers and holders that keep the descriptors, the changes of the patch
were made to the tree once more (release build, one run each): the cut and the close with a
keeper in test_posix_flash failed, the close with a keeper in test_posix_retained failed, and
`wdg_selftest retained`, `wdg_selftest watchdog-cause 100`, `flash_selftest task-cut` (1:5 and
11:1) and both `end-while-writing` ended with 1, after a start that found a file "in use"
(`end-while-writing`'s child also with 81); of the system tests, the eight of ends that left a
lock to the kernel failed and the three that close in order passed. Without the changes all of
them passed.

The test of the stores after the unlock passes with that patch, which leaves the private mapping
in place. With `posix_flash_unlock()` as `7de1f51` had it (the lock removed, the mapping left
shared) in the fixed tree, it failed in 200 of 200 runs, and so did both `end-while-writing`
tests, the child ending with 85 every time.

Wrong fixes planted in the fixed tree one at a time, each of which at least one of these tests
fails: the releases only where CI failed, in the power cut without a kernel; `plat_reset()`
releasing before it records the reset, the power cut without a kernel before it destroys the
cell, the payload before it records its reset; the flash file's lock released and the cell's
not, and the reverse; no release at a power loss in `plat_reset()`; none when the reset comes
from a thread outside the scheduler; none in the shutdown guard, which only
`end-while-writing guard` catches; `posix_flash_unlock()` removing the lock before it replaces
the mapping, which only the two `end-while-writing` tests catch (85); and fcn_boot or the node
without the closes of its orderly end, which the tests of the ends that close in order catch.

**Evidence.** [failing output](buglog/012-next-start-found-files-still-locked/failing-output.txt),
[patch that re-creates the bug](buglog/012-next-start-found-files-still-locked/reintroduce.patch).
The patch takes the releases out again: the unlocks before the three `_exit()` calls, the
`flock(LOCK_UN)` of the two closes, and the payload's close. The verification runs the two
Unity tests, `wdg_selftest retained`, `flash_selftest end-while-writing guard` and the eight
system tests against it. The bug is in commits `934df0f` to `facab85`. The failing output
cites the lines of the tests in `28d8f7a`, the commit with the fix.

---

## 013 A test read a window of one-byte enums as an array of int

**Found** 2026-11-28, Phase 7, the first time lib/'s unit tests ran on the Cortex-M3 (QEMU's
mps2-an385, arm-none-eabi-gcc 13.2.1 with newlib-nano), by `tests/unit/test_e2e_sm.c`. Three of
its 20 tests failed there, the three that check a cleared window, and passed on the host as
they always had:

```
tests/unit/test_e2e_sm.c:163:test_check_init_empties_the_window_and_enters_nodata:FAIL: Element 0 Expected 4 Was 67372036
tests/unit/test_e2e_sm.c:163:test_nodata_leaves_for_init_on_any_message_without_error:FAIL: Element 0 Expected 4 Was 67372036
tests/unit/test_e2e_sm.c:163:test_an_error_in_invalid_clears_the_window:FAIL: Element 0 Expected 4 Was 67372036
```

67,372,036 is 0x04040404: four window entries of E2E_P_NOTAVAILABLE (4) read as one int.

**Cause.** The bug was in the test, not in lib/e2e. `expect_window_cleared()` checked the
window with `TEST_ASSERT_EACH_EQUAL_INT(E2E_P_NOTAVAILABLE, s_sm.window, E2E_SM_WINDOW_MAX)`.
The window is an array of `e2e_p_check_status_t` (lib/e2e/e2e_sm.h), and Unity's assertion
takes the array through a `void` pointer and reads `int`s from it, so the compiler cannot see
that the element types differ. The size of an enum is the ABI's choice. On x86-64 it is an int,
and the test was right by accident. The Arm EABI that arm-none-eabi-gcc follows uses the
smallest type that holds the values (readelf -A shows `Tag_ABI_enum_size: small` for lib/e2e's
objects), here one byte: the assertion compared four entries at a time with 4 and read 48 bytes
past the 16-byte window. A window whose entries had all been 0 would have passed while reading
past the array.

The target keeps the small enums. newlib for arm-none-eabi is built with them, and a program
with an object compiled with `-fno-short-enums` makes the linker warn that the object "uses
32-bit enums yet the output is to use variable-size enums".

**Fix.** The window is compared entry by entry, each entry converted to int, with its index in
the message. That is right whatever the size of the enum. It is the only Unity array assertion
over an enum in tests/unit and tests/platform; the others are over bytes and int64_t.

**Regression test.** The test that found it, run on the target: `scripts/test-target.sh` runs
every unit test in QEMU, in `scripts/check.sh` and in CI's target job. The host cannot show the
bug: with `reintroduce.patch` the host's test_e2e_sm passes all 20 tests (gcc 13 on x86-64).
The entry therefore has the marker `target`, and `scripts/buglog-verify.sh --target` verifies
it on the cm3 preset in QEMU, where the test fails with the patch (3 of 20) and passes without
it.

**Evidence.** [failing output](buglog/013-small-enums-read-as-int/failing-output.txt) (the
verification's run with the patch),
[patch that re-creates the bug](buglog/013-small-enums-read-as-int/reintroduce.patch). The bug
is in commits `8dae382` to `38f10c2`. The patch changes the test itself, so the failing output
and the excerpt above cite the lines of `tests/unit/test_e2e_sm.c` with the patch applied to
`6473973`, the commit with the fix; line 163 is the same in `38f10c2`.

---

## 014 A frame from another node could end on the bus before it was sent

**Found** 2026-12-06, Phase 8, by `tests/platform/test_posix_can.c` under ThreadSanitizer
(`scripts/test-tsan.sh`). `test_received_frames_reach_the_driver_in_order_with_their_bus_time`
failed in about 2 of 60 runs during the work on another finding, at `cdb01e5` already, and in
14 of 200 runs of the test program at `2809c60` (in the debug build, in 0 of 100):

```
tests/platform/test_posix_can.c:502:test_received_frames_reach_the_driver_in_order_with_their_bus_time:FAIL: Expected TRUE Was FALSE
```

The check is `received.eof_ns >= before_ns`: the end of frame the driver was given for a frame
lay before the moment the test took right before the other participant sent the frame.

**Cause.** A pass of the hardware thread ([posix_can.c](../platform/posix/posix_can.c)) reads
the clock once and gives that time to everything it does, the frames it reads from the
transport included. It read the clock first and the transport later, after the simulation
control commands and the driver's commands. A frame that came in between got the pass's time as
its arrival, a time from before it was sent. On a bus that has been free for a frame length, a
received frame ends at its arrival ([can_ctrl.h](../lib/can/can_ctrl.h), "Receive"), so the
frame ended on the modelled bus before it was sent, and the driver was given that end of frame.
The window is the time from the read of the clock to the read of the transport: short in the
debug build, longer under ThreadSanitizer, whose instrumentation slows the thread down, so that
the test's send fell into it a few times in a hundred. So the host only widened the window; the
regression test below shows the bug in the debug build in every run. The driver's commands were
already taken before the clock, for the same reason (a restart must not start before it was
requested).

**Fix.** A pass takes the driver's commands and reads the transport first, and reads the clock
after both: everything it read was there at that time. The frames are kept until the point of
the pass where they were handed to the model before, so the model gets the same inputs in the
same order, with a time no earlier than the arrival of any of them. The frames read in one pass
still share its time.

**Regression test.** `test_a_frame_sent_in_the_middle_of_a_pass_does_not_end_before_it_was_sent`
in `tests/platform/test_posix_can.c` puts a frame into that window in every run. It stops the
hardware thread at its hold point (see 006), which a pass reaches after it has read the clock,
has the other participant send a frame, waits until a third participant has the frame (the
sender sends to the ports of the bus in order, the node's before the third participant's), and
lets the thread go on. Before that it waits until the bus has been free for longer than the
frame, so that the frame ends at its arrival and not one frame length after the controller
started. The test failed in 30 of 30 runs with the patch below (release preset), and in 30 of 30
with the driver of `2809c60` (debug preset). With the fix, the program passed in 300 of 300 runs
under ThreadSanitizer and in 100 of 100 in the debug build.

**Evidence.** [failing
output](buglog/014-received-frame-stamped-before-it-was-sent/failing-output.txt), [patch that
re-creates the bug](buglog/014-received-frame-stamped-before-it-was-sent/reintroduce.patch).
The patch moves the read of the transport back behind the clock and the driver's commands,
where it was. The bug is in commits `a4039fa` to `3ba02d1`. The failing output cites the lines
of `tests/platform/test_posix_can.c` in the commit with the fix; the excerpt above cites line
502 in `2809c60`.

---

## 015 A Board's run that did not stop in order passed the end of a test or a bench session

**Found** 2026-12-09, Phase 8, in the mutation sweep of the Python tools. A mutant that made the
end of a bench session skip its first step, the stop of each Board's current run, survived every
test. The test written to tell the two apart,
`test_a_board_run_that_does_not_stop_in_order_fails_the_session` in
`tests/python/test_runner.py`, passed with the mutant and failed on the code as it was, for a
stand-in node that ignores SIGTERM and for one that ends with status 3 when stopped:

```
>       with pytest.raises(runner.BenchFailure, match=problem):
E       Failed: DID NOT RAISE BenchFailure
```

The test starts a Board (fcn_tools.node.Board) in a session and leaves the block while the Board
runs; the session should fail, as it fails for a node started with `start_node()` that does not
stop in order.

**Cause.** The end of a bench session (`Session.close()`,
[runner.py](../tools/fcn_tools/runner.py)) first stopped the current run of every Board with
`Board.stop()`, and let a `TimeoutExpired` pass with the comment "reported below: killed, no
statistics". The checks below did not report it. `NodeProcess.stop()` kills a run that has not
ended in time before it raises, and both a stop and a kill count the end as noticed: the caller
has seen or decided how the run ended. The checks therefore saw a run that no longer ran, whose
end had been noticed, and whose status was neither 0 (whose statistics are checked) nor a reset
(which the bench did not wait for), and found nothing: not the -9 of a run killed for ignoring
SIGTERM, nor a status such as 3. A node started with `start_node()` is stopped by
`_stop_in_order()`, which reports both, so only a Board's run got through.

The runner took this end from the harness of the system tests, where it was first: the teardown
of `start_board` in [tests/conftest.py](../tests/conftest.py) stopped the Board's run the same
way before `started_nodes` checked the runs, with the comment "started_nodes reports it: killed,
no statistics". (A run that ended with a reset's status, 21 say, was reported in both places,
but as a reset nobody waited for.)

No result and no test is known to have passed because of it. Every bench and every system test
with a Board stops the Board itself, or waits for the end of its run, and checks the status
before the session or the test ends; the end checks are there for the one that does not.

**Fix.** Both ends leave a Board's current run to the loop that stops and checks every run, which
it is one of, and call `Board.stop()` only after the checks, to wait for the Board's thread. In
tests/conftest.py that loop is in the fixture `started_nodes`, so `start_board` has no teardown
of its own any more and hands its Boards over in a new fixture, `started_boards`.

**Regression test.** In the runner, the test that caught it (`test.sh`). In the harness,
`test_a_node_that_does_not_stop_in_order_at_the_end_of_the_test_fails_it` in
`tests/python/test_harness.py` now also leaves a Board running in a scratch suite, with a
stand-in for the node and fcn_boot that ignores SIGTERM or ends with status 21
(`test-harness.sh`). Neither needs a build.

**Evidence.** [failing
output](buglog/015-board-run-that-did-not-stop-passed-unseen/failing-output.txt), [patch that
re-creates the bug](buglog/015-board-run-that-did-not-stop-passed-unseen/reintroduce.patch).
The patch puts both ends back as they were. The bug is in commits `36e10ca` to `4c0c9a2` in
tests/conftest.py, and in commits `326f7fe` to `4c0c9a2` in the runner. The excerpt above is
from the run of the test on the sources of `7407daa`; the failing output, a run of both test
scripts with the patch applied to the fix, cites the lines of the tests in the commit with the
fix.
