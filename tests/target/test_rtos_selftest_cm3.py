# SPDX-License-Identifier: MIT
"""The FreeRTOS self-test of the Cortex-M3 build in QEMU (tests/cm3/rtos_selftest.c): the node's
platform layer under the real kernel, port and NVIC, where the node cannot show it.

One QEMU process runs the program six times (it resets itself between the steps, and QEMU keeps
the RAM, so the retained cell carries the reason across): once with the checks of a run (time
across a wrap of timer 0, also with timer 0's interrupt held off, a critical section against
IRQ 31, the log ring paced and flooded from a task and from an interrupt, and the two writers
against each other in the ring, the high-water mark of a known frame), then once per fatal path,
each read by the next start; each fatal path must first send the line the ring still held. The
program prints numbers; the judging is here. The console is in the artifacts directory,
test_rtos_selftest_cm3/uart0.log.

QEMU runs without -icount: the program's pacing (1.5 s of reads, 20 ms between log lines) is
host time, and nothing here is a figure.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from fcn_tools import qemu

pytestmark = [pytest.mark.target, pytest.mark.timeout(300)]

#: Far above what the six starts need (a few seconds of guest time); never a figure.
RUN_TIMEOUT_S = 120.0

#: The reason each start reads: the one the start before it left.
EXPECTED_STARTS = [(1, "POWER_ON"), (2, "ASSERT"), (3, "STACK_OVERFLOW"), (4, "MALLOC_FAILED"),
                   (5, "MALLOC_FAILED"), (6, "IMAGE_FAULT")]

#: The line each start ends with, in the host's format ("FATAL <what>: <detail>"), and the
#: reset's own line where plat_reset() resets (a fault resets from its handler: no such line).
EXPECTED_ENDS = [
    (r"FATAL assertion failed: \S*rtos_selftest\.c \d+", "ASSERT"),
    (r"FATAL stack overflow in task: overflow 0", "STACK_OVERFLOW"),
    (r"FATAL pvPortMalloc failed: free heap bytes \d+", "MALLOC_FAILED"),
    (r"FATAL _sbrk: newlib asked for heap memory", "MALLOC_FAILED"),
    (r"FATAL UsageFault: cfsr 0x00010000 ", None),  # UNDEFINSTR, from the fault handler
]

#: The line that names the step each of starts 1 to 5 ends with, logged with the drain held off
#: (rtos_selftest.c, announce()): only the fatal path's flush sends it.
EXPECTED_NEXT = ["configASSERT(false)", "a task whose frame is larger than its stack",
                 "pvPortMalloc() of more than the heap", "malloc(), newlib's heap",
                 "an undefined instruction"]

PACED_LINES = 100
FLOOD_LINES = 200
FLOOD_FILL = "the drain is held off, so these lines fill the ring"
CONTENTION_TEXT = f"{FLOOD_FILL}; a long line takes long to copy"
CONTENTION_ROUNDS = 40
#: Timer 1's lines the phase waits for, and the cap on its rounds (rtos_selftest.c).
CONTENTION_ISR_MIN = 200
CONTENTION_ROUNDS_MAX = 400
KNOWN_FRAME = 600
#: What a call adds to a frame besides its locals (saved registers, alignment), at most.
CALL_OVERHEAD = 64

#: A start's line, whole: what follows it up to the next one is how that start ended.
_START = re.compile(r"^\[[ 0-9.]+\] I selftest: start (\d+) of 6: reset cause (\w+), "
                    r"expected (\w+)$", re.MULTILINE)


class Console(str):
    """The console of the run, with where it is."""
    path: Path


def _fail(console: Console, message: str) -> None:
    tail = "\n".join(line for line in console.splitlines()[-40:])
    pytest.fail(f"{message}; see {console.path}\n{tail}", pytrace=False)


def _numbers(console: Console, pattern: str) -> tuple[int, ...]:
    match = re.search(pattern, console, re.MULTILINE)
    if match is None:
        _fail(console, f"/{pattern}/ not on the console")
    return tuple(int(group, 0) for group in match.groups())


@pytest.fixture(scope="module")
def console(target_build, artifacts_root) -> Console:
    """One QEMU process running the self-test to its last start; the console."""
    if not qemu.available():
        message = f"{qemu.QEMU} not found (install it: apt install qemu-system-arm)"
        if os.environ.get("FCN_REQUIRE_TARGET", "0") == "1":
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)
    work = artifacts_root / "test_rtos_selftest_cm3"
    work.mkdir(parents=True, exist_ok=True)
    flash = work / "flash.bin"
    flash.write_bytes(b"\xff" * qemu.DEVICE_SIZE)  # unused by the program; QEMU needs the file
    result = qemu.run(target_build["rtos_selftest"], flash, work, RUN_TIMEOUT_S,
                      until=r"I selftest: (done|FAILED)")
    flash.unlink()
    text = Console(result.uart0)
    text.path = work / "uart0.log"
    if "FATAL watchdog" in text:
        _fail(text, "a watchdog reset, which the self-test never arms (host load?)")
    if result.ended != "matched":
        _fail(text, f"the self-test did not finish ({result.ended})")
    return text


def test_every_start_reads_the_reason_the_one_before_left(console):
    starts = [(int(number), cause) for number, cause, _ in _START.findall(console)]
    assert starts == EXPECTED_STARTS, f"see {console.path}"
    assert not re.search(r"I selftest: FAILED", console), f"see {console.path}"
    assert re.search(r"I selftest: done: each reason was read by the next start$", console,
                     re.MULTILINE)


def test_each_fatal_path_reports_in_the_hosts_format_then_resets(console):
    # The starts split the console: the text before start n + 1 is how start n ended.
    pieces = _START.split(console)[4::4]  # the text after each start line
    assert len(pieces) == len(EXPECTED_STARTS)
    for (fatal, reason), text in zip(EXPECTED_ENDS, pieces):
        found = re.search(rf"^{fatal}", text, re.MULTILINE)
        assert found is not None, f"/{fatal}/ missing: {text[-600:]}"
        tail = text[found.end():]
        if reason is not None:
            # plat_reset(): the stack report, then the reset's line last. (2044 or 2048: the
            # port aligns the top of a 2048-byte stack down to 8, cm3_stack.h.)
            assert re.search(r"^stack control peak \d+ of 204[48] bytes$", tail, re.MULTILINE)
            assert tail.rstrip().endswith(f"reset: {reason}"), tail[-300:]
        else:
            assert "reset:" not in tail
    assert "FATAL" not in pieces[-1]


def test_each_fatal_path_first_sends_what_the_ring_held(console):
    """Each step's line was still in the ring when the step failed (the drain was held off), so
    it reaches the console only through the fatal path's flush (cm3_reset.h, cm3_fatal_flush()),
    and must come before the FATAL line: the asserts and hooks, _sbrk() and the fault handler."""
    pieces = _START.split(console)[4::4]
    for step, text in zip(EXPECTED_NEXT, pieces):
        line = re.search(rf"^\[[ 0-9.]+\] I selftest: next: {re.escape(step)}$", text, re.MULTILINE)
        fatal = re.search(r"^FATAL ", text, re.MULTILINE)
        assert line is not None, f"the line held in the ring before '{step}' never came out: " \
                                 f"{text[-600:]}"
        assert fatal is not None and line.end() < fatal.start(), text[-600:]


def test_the_main_stacks_handler_peak_is_measured_from_the_first_task_on(console):
    """The main stack is painted whole at the first plat_task_enter() (cm3_stack.h), so the
    handlers' peak is what they used, with nothing of main() left in it: starts 3 and 4 fail in
    a task, and their handlers are only the kernel's (the tick, the switch), far less than
    main() used before the scheduler, and less than 256 bytes, which a paint that stopped below
    main()'s frame (256 bytes below its stack pointer) could never have shown."""
    pieces = _START.split(console)[4::4]
    msp = [re.search(r"^stack MSP peak (\d+) of (\d+) bytes \(main before the scheduler (\d+)\)$",
                     text, re.MULTILINE) for text in pieces[:4]]
    assert all(msp), "a stack report without its MSP line"
    for found in msp:
        peak, size, main_peak = (int(group) for group in found.groups())
        assert 0 < peak < size and 0 < main_peak < size
    for found in msp[2:4]:
        peak, _, main_peak = (int(group) for group in found.groups())
        assert peak < 256 and peak < main_peak, found[0]


def test_time_never_goes_backwards_across_the_wrap_from_a_task_and_an_isr(console):
    task_reads, isr_reads, task_back, isr_back, shared_back, before, after = _numbers(
        console, r"I selftest: time: task reads (\d+), isr reads (\d+), backwards: task (\d+) "
                 r"isr (\d+) shared (\d+); wraps before (\d+) after (\d+)$")
    # Both contexts read many times, and the reads straddle timer 0's wrap.
    assert task_reads > 1000 and isr_reads > 100
    assert (before, after) == (0, 1)
    assert (task_back, isr_back, shared_back) == (0, 0, 0)


def test_time_never_goes_backwards_while_the_wrap_is_pending(console):
    """Timer 0's interrupt held off across its wrap: the reads see the wrap only through its
    pending flag (time_extend.h, THE READ), and the count after the unmask agrees with them."""
    reads, pending, backwards, before, after = _numbers(
        console, r"I selftest: time masked: reads (\d+), with the wrap pending (\d+), backwards "
                 r"(\d+); wraps before (\d+) after (\d+)$")
    assert pending == 1000 and reads > pending
    assert backwards == 0
    assert (before, after) == (1, 2)


def test_a_critical_section_holds_irq31_off_until_its_exit(console):
    basepri, held, rounds1, at_exit, rounds2, outside, rounds3 = _numbers(
        console, r"I selftest: critical: basepri (0x[0-9a-f]+), held off (\d+) of (\d+), taken "
                 r"at the exit (\d+) of (\d+), taken at once outside (\d+) of (\d+)$")
    # configMAX_SYSCALL_INTERRUPT_PRIORITY, all 8 bits as QEMU implements them.
    assert basepri == 0xA0
    assert held == rounds1 == 20
    assert at_exit == rounds2 == 20
    # The control: the same interrupt is not held off outside a critical section.
    assert outside == rounds3 == 20


#: A line of lib/log's format, whole: what every line the ring carried must be.
_LOG_LINE = re.compile(r"^\[ *\d+\.\d{6}\] I selftest: (ring (paced|flood) line \d+ of \d+.*"
                       r"|ring contention line \d+: .*|isr (paced|flood|contention) line \d+)$")


def _whole_lines(console: Console, kind: str) -> None:
    """Every line of the `kind` phase, from the task or the interrupt, arrived whole: one
    writer's line never inside another's."""
    for line in console.splitlines():
        if f"{kind} line" in line:
            assert _LOG_LINE.match(line), f"a cut or mixed line: {line!r}"


def _isr_lines(console: Console, kind: str) -> list[int]:
    return [int(n) for n in re.findall(rf"I selftest: isr {kind} line (\d+)$", console,
                                       re.MULTILINE)]


def test_the_log_ring_loses_nothing_at_50_lines_a_second(console):
    total, isr_total, put, dropped = _numbers(
        console, r"I selftest: log: paced (\d+) lines and (\d+) from an isr, (\d+) into the ring, "
                 r"(\d+) dropped$")
    # Timer 1's interrupt logged every 10 ms for the 2 s of the paced lines.
    assert total == PACED_LINES and isr_total > 50
    assert (put, dropped) == (PACED_LINES + isr_total, 0)
    seen = [int(n) for n in re.findall(r"I selftest: ring paced line (\d+) of 100$", console,
                                       re.MULTILINE)]
    assert seen == list(range(1, PACED_LINES + 1))
    # The interrupt's lines (the sink's handler-mode form) are all there, in order.
    assert _isr_lines(console, "paced") == list(range(1, isr_total + 1))
    _whole_lines(console, "paced")


def test_the_log_ring_counts_what_a_flood_drops_and_never_cuts_a_line(console):
    total, isr_total, put, dropped, peak, size = _numbers(
        console, r"I selftest: log: flood (\d+) lines and (\d+) from an isr, (\d+) into the ring, "
                 r"(\d+) dropped, ring peak (\d+) of (\d+) bytes$")
    assert total == FLOOD_LINES and put + dropped == FLOOD_LINES + isr_total
    assert put > 0 and dropped > 0
    assert size == 4096 and peak <= size
    # The drain was held off throughout and nothing left the ring, so the room only shrank, and
    # each writer's lines only grow longer: of each writer's lines the first few are in the
    # ring, whole and in order, and every later one was dropped whole.
    _whole_lines(console, "flood")
    lines = re.findall(r"^.*ring flood line.*$", console, re.MULTILINE)
    task_put = len(lines)
    assert [int(re.search(r"ring flood line (\d+) of", line).group(1)) for line in lines] == \
        list(range(1, task_put + 1))
    assert all(line.endswith(f"of {FLOOD_LINES}: {FLOOD_FILL}") for line in lines)
    isr_put = len(_isr_lines(console, "flood"))
    assert _isr_lines(console, "flood") == list(range(1, isr_put + 1))
    assert task_put + isr_put == put
    # Both writers got lines into the ring, and both had lines dropped and counted.
    assert 0 < task_put < FLOOD_LINES
    assert 0 < isr_put < isr_total


def test_lines_from_a_task_and_an_isr_never_mix_in_the_ring(console):
    """The task's long lines back to back against timer 1's interrupt every 100 us (the
    CONTENTION phase): the interrupt lands in the task's copy into the ring many times, and only
    the writers' critical section keeps the lines apart. Every line between the phase's first and
    last is whole, each writer's lines come in order (with gaps only where lines were dropped),
    and what reached the console is what the ring's counts say went into it. The phase runs
    until the interrupt has logged CONTENTION_ISR_MIN lines; timer 1 runs on host time, so only
    a host that held it off until the cap ends the phase short of that."""
    total, isr_total, put, dropped, rounds = _numbers(
        console, r"I selftest: log: contention (\d+) lines and (\d+) from an isr, (\d+) into the "
                 r"ring, (\d+) dropped, (\d+) rounds$")
    lines = console.splitlines()
    begin = next(n for n, line in enumerate(lines)
                 if line.endswith("I selftest: contention: begin"))
    end = next(n for n, line in enumerate(lines) if "I selftest: log: contention " in line)
    phase = lines[begin + 1:end]
    cut = [line for line in phase if not _LOG_LINE.match(line)]
    assert not cut, f"{len(cut)} cut or mixed lines, the first {cut[:3]}; see {console.path}"
    task = [int(re.search(r"ring contention line (\d+): ", line).group(1))
            for line in phase if "ring contention line" in line]
    isr = [int(re.search(r"isr contention line (\d+)$", line).group(1))
           for line in phase if "isr contention line" in line]
    assert all(line.endswith(CONTENTION_TEXT) for line in phase if "ring contention" in line)
    assert all(b > a for a, b in zip(task, task[1:])) and all(b > a for a, b in zip(isr, isr[1:]))
    assert put + dropped == total + isr_total
    assert len(task) + len(isr) == put, f"{len(task)} + {len(isr)} lines seen, {put} put"
    # The ring filled once a round (the first drop ends one), at least CONTENTION_ROUNDS times,
    # and the interrupt logged many times while the task wrote: the phase ends early only at the
    # cap, which says nothing about the ring but that the host held timer 1 off.
    assert CONTENTION_ROUNDS <= rounds <= CONTENTION_ROUNDS_MAX
    assert dropped >= rounds and total > 10 * rounds
    if isr_total < CONTENTION_ISR_MIN:
        assert rounds == CONTENTION_ROUNDS_MAX, (
            f"the phase ended after {rounds} rounds with {isr_total} lines from the interrupt")
        _fail(console, f"timer 1's interrupt logged {isr_total} lines in {rounds} rounds, fewer "
                       f"than the {CONTENTION_ISR_MIN} the phase needs (host load? QEMU runs "
                       f"without -icount, so a loaded host can hold timer 1 off)")


def test_the_high_water_mark_sees_a_known_600_byte_frame(console):
    frame, before, after, configured = _numbers(
        console, r"I selftest: stack: (\d+)-byte frame: peak before (\d+), after (\d+), of (\d+) "
                 r"bytes$")
    assert frame == KNOWN_FRAME
    assert before < KNOWN_FRAME <= after <= before + KNOWN_FRAME + CALL_OVERHEAD < configured
    # The report plat_reset() prints before the reset says the same.
    assert re.search(rf"^stack deep peak {after} of {configured} bytes$", console, re.MULTILINE)


def test_the_one_task_query_gives_each_task_its_entry_of_the_report(console):
    """plat_stack_task(), which BMS_TaskStats uses, against plat_stack_report(): control, deep
    and IDLE at least, every one the same, and no name that is not registered found."""
    tasks, differ, unknown = _numbers(
        console, r"I selftest: stack: query of (\d+) tasks, (\d+) differ from the report, (\d+) "
                 r"unknown names found$")
    assert tasks >= 3 and differ == 0 and unknown == 0, (tasks, differ, unknown)
