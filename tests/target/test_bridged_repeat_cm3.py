# SPDX-License-Identifier: MIT
"""TargetBoard.bridged() and repeat_on_watchdog() (conftest.py, TIMES), with fakes for QEMU and
the bridge: a start after a WATCHDOG reset that the scenario does not cause turns any failure of
the block into UnexpectedWatchdog, which repeat_on_watchdog() repeats the run once for. Not only
an assertion: a node reset while a test talks UDS to it surfaces as udsoncan's TimeoutException
(fcn_tools.diag's P2client of 1 s is shorter than a restart), and the run must be repeated for
that too. A failure with no such start is the test's own, and stays as it is. A run whose
scenario resets the node itself (an ECUReset's REQUESTED start, named in expected_starts as
test_link_cm3.py's ECUReset case and test_update_cm3.py name it) is repeated for a WATCHDOG start
after that one too, by both repeats, and for one before it (the run ended before the start it
would have caused) or after two named starts in their order; not without expected_starts (a
start of a cause the scenario does not name rules the repetition out), not after the named
starts out of their order, not beside one more REQUESTED start than named or another FATAL line,
and a REQUESTED start alone, with no WATCHDOG start, repeats nothing.

TargetBoard.flasher() and repeat_on_host_stall(), with a fake flasher (tester.run_flasher) and a
fake bridge that has the real one's guest_silences(): a flasher step that failed as a stall
makes one fail, with a pause of the guest longer than GUEST_SILENCE_S that it resumed from in
that step or the one before (also wholly in the one before), is repeated once; a pause too
short, one before those steps, or a failure of another kind (a negative response) is returned
for the test to judge; a second stall fails; and repeat_on_watchdog() does not repeat a stall.

TargetBoard.power_on(repeat=True), with a fake qemu.run() that writes the flash file as a start
would: a run whose only fault is a WATCHDOG start, alone or after the starts and FATAL lines the
scenario names (a faulting trial's), is repeated once from the flash file as it was before it,
the first run's file kept in its run<N>/; a run not asked to repeat, one with another FATAL
line, one FATAL line more than the scenario names or one of another kind, a start not named,
one that failed with no WATCHDOG start, and a second such start fail, and a run that expects a
WATCHDOG start cannot be repeated for one.

No QEMU runs here; the module is in tests/target because the `board` fixture is.
"""
from __future__ import annotations

import threading
import time

import pytest
import udsoncan.exceptions

from fcn_tools import canbridge, qemu, tester

pytestmark = pytest.mark.target

_POWER_ON = "I boot: fcn_boot 1.0.0 starting: reset cause POWER_ON\n"
_REQUESTED = "I boot: fcn_boot 1.0.0 starting: reset cause REQUESTED\n"
_FATAL_WATCHDOG = "FATAL watchdog: pc 0x21004ef8\n"
_WATCHDOG_START = "I boot: fcn_boot 1.0.0 starting: reset cause WATCHDOG\n"
#: A first attempt's console: the power-on, the watchdog's FATAL line, a start after it.
_WATCHDOG = _POWER_ON + _FATAL_WATCHDOG + _WATCHDOG_START
#: A first attempt of a scenario that resets the node itself (an ECUReset): its REQUESTED start,
#: then the watchdog's FATAL line and a start after it.
_WATCHDOG_AFTER_RESET = _POWER_ON + _REQUESTED + _FATAL_WATCHDOG + _WATCHDOG_START
_IMAGE_FAULT = "I boot: fcn_boot 1.0.0 starting: reset cause IMAGE_FAULT\n"
#: A faulting trial's attempt, as test_node_cm3.py's payload fault prints it: its UsageFault,
#: then the start after the IMAGE_FAULT reset it causes.
_FAULTING_ATTEMPT = ("FATAL UsageFault: cfsr 0x00010000 hfsr 0x00000000 pc 0x21102374\n"
                     + _IMAGE_FAULT)
#: A faulting trial's three attempts, the rollback to node A, and node A's watchdog reset.
_TRIAL_THEN_WATCHDOG = _POWER_ON + _FAULTING_ATTEMPT * 3 + _FATAL_WATCHDOG + _WATCHDOG_START
_TRIAL_STARTS = ("IMAGE_FAULT",) * 3
_TRIAL_FATAL = ("FATAL UsageFault",) * 3


class _FakeBridge:
    """canbridge.Bridge's face that bridged() uses: connected at once."""

    def __init__(self, spec: str, path, sim_port: int = 0, fault: str = "none") -> None:
        path.mkdir(parents=True, exist_ok=True)

    def __enter__(self) -> "_FakeBridge":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def chardev_args(self) -> list[str]:
        return []

    def wait_connected(self, timeout: float) -> bool:
        return True


def _fake_board(consoles: list[str]):
    """qemu.Board's face that bridged() uses; the n-th board made shows consoles[n]."""
    made = []

    class FakeBoard:
        def __init__(self, *args, **kwargs) -> None:
            self.console = consoles[len(made)]
            made.append(self)

        def start(self) -> None:
            pass

        def kill(self) -> None:
            pass

        def running(self) -> bool:
            return True

        def uart0(self) -> str:
            return self.console

    return FakeBoard, made


@pytest.mark.parametrize("error", [AssertionError("pong not answered"),
                                   udsoncan.exceptions.TimeoutException("no answer in P2")],
                         ids=["assertion", "udsoncan-timeout"])
def test_a_failed_block_after_an_unexpected_watchdog_start_is_repeated_once(
        board, ports, monkeypatch, error):
    fake, made = _fake_board([_WATCHDOG, _POWER_ON])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    def attempt() -> str:
        with board.bridged(ports):
            if len(made) == 1:
                raise error
        return "passed"

    with pytest.warns(UserWarning, match=r"repeated once: .*host load\?"):
        assert board.repeat_on_watchdog(attempt) == "passed"
    assert len(made) == 2
    assert (board.dir / "repeated.txt").exists()


def _failing_once(board, ports, made):
    """An attempt whose block fails in the first run (as a node reset while the tester waits
    makes it fail) and passes in the second."""
    def attempt() -> str:
        with board.bridged(ports):
            if len(made) == 1:
                raise udsoncan.exceptions.TimeoutException("no answer in P2")
        return "passed"
    return attempt


@pytest.mark.parametrize("repeat", ["repeat_on_watchdog", "repeat_on_host_stall"])
def test_a_watchdog_start_after_the_scenarios_own_reset_is_repeated_once(
        board, ports, monkeypatch, repeat):
    fake, made = _fake_board([_WATCHDOG_AFTER_RESET, _POWER_ON + _REQUESTED])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    with pytest.warns(UserWarning, match=r"repeated once: .*host load\?"):
        assert getattr(board, repeat)(_failing_once(board, ports, made),
                                      expected_starts=("REQUESTED",)) == "passed"
    assert len(made) == 2
    assert (board.dir / "repeated.txt").exists()


@pytest.mark.parametrize("console, expected_starts", [
    # A WATCHDOG start in node A's part of an update, before its ECUReset: the run ended before
    # the start it would have caused.
    (_WATCHDOG, ("REQUESTED",)),
    # Two starts the scenario causes, in the order it names them, then a WATCHDOG start.
    (_POWER_ON + _REQUESTED + _IMAGE_FAULT + _FATAL_WATCHDOG + _WATCHDOG_START,
     ("REQUESTED", "IMAGE_FAULT")),
], ids=["before-the-scenarios-start", "after-two-in-order"])
def test_a_watchdog_start_before_or_after_the_scenarios_starts_is_repeated_once(
        board, ports, monkeypatch, console, expected_starts):
    fake, made = _fake_board([console, _POWER_ON])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    with pytest.warns(UserWarning, match=r"repeated once: .*host load\?"):
        assert board.repeat_on_host_stall(_failing_once(board, ports, made),
                                          expected_starts=expected_starts) == "passed"
    assert len(made) == 2


@pytest.mark.parametrize("console, expected_starts", [
    (_WATCHDOG_AFTER_RESET, ()),
    (_WATCHDOG_AFTER_RESET + _REQUESTED, ("REQUESTED",)),
    (_POWER_ON + _REQUESTED + "FATAL hard fault: pc 0x21004ef8\n" + _FATAL_WATCHDOG
     + _WATCHDOG_START, ("REQUESTED",)),
    # The scenario's two starts, but not in the order it names them.
    (_POWER_ON + _IMAGE_FAULT + _REQUESTED + _FATAL_WATCHDOG + _WATCHDOG_START,
     ("REQUESTED", "IMAGE_FAULT")),
], ids=["requested-not-named", "one-more-requested", "another-fatal-line", "out-of-order"])
def test_a_watchdog_start_beside_what_the_scenario_does_not_cause_is_not_repeated(
        board, ports, monkeypatch, console, expected_starts):
    fake, made = _fake_board([console, _POWER_ON + _REQUESTED])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    with pytest.raises(pytest.fail.Exception, match=r"start after a WATCHDOG reset"):
        board.repeat_on_host_stall(_failing_once(board, ports, made),
                                   expected_starts=expected_starts)
    assert len(made) == 1
    assert not (board.dir / "repeated.txt").exists()


class _SilentBridge(_FakeBridge):
    """_FakeBridge with the guest's silences of the real bridge's guest_silences(), set by the
    test (begin, end in time.monotonic())."""
    silences: list[tuple[float, float]] = []   # one list, filled in place

    def __init__(self, spec: str, path, sim_port: int = 0, fault: str = "none") -> None:
        super().__init__(spec, path, sim_port)
        self._lock = threading.Lock()
        self._silences = _SilentBridge.silences   # the list the fake flasher fills

    guest_silences = canbridge.Bridge.guest_silences


def _failed_report(error: str, previous_start_s: float = 0.0,
                   previous_s: float = 0.05) -> dict:
    """A flasher's report whose step transfer failed with `error`, after request_download,
    which started `previous_start_s` after the flasher's first request and took `previous_s`."""
    return {"result": "failed", "failed_step": "transfer", "steps": [
        {"name": "request_download", "start_s": previous_start_s, "ok": True,
         "duration_s": previous_s},
        {"name": "transfer", "start_s": previous_start_s + previous_s, "ok": False,
         "error": error, "duration_s": 1.0}]}


def _fake_flasher(monkeypatch, results: list[tuple[int, dict]], silence_s: float,
                  silence_at_s: float = 0.0, runs_s: float = 0.0):
    """tester.run_flasher() giving results[n] at its n-th call, which lasts `runs_s`, the bridge
    then seeing a pause of the guest of `silence_s` that it resumed from, `silence_at_s` after
    the call began: with both 0, inside any window of the call's steps that starts at the
    flasher's start."""
    calls = []

    def run_flasher(can_spec, image, report, *options):
        now = time.monotonic()
        _SilentBridge.silences[:] = [(now + silence_at_s, now + silence_at_s + silence_s)]
        calls.append(options)
        status, loaded = results[len(calls) - 1]
        time.sleep(runs_s)
        return status, loaded, ""

    monkeypatch.setattr(tester, "run_flasher", run_flasher)
    monkeypatch.setattr(canbridge, "Bridge", _SilentBridge)
    return calls


def _flash_once(board, ports) -> int:
    with board.bridged(ports) as run:
        return board.flasher(run, "--slow-link").status


@pytest.mark.parametrize("error", ["timeout: no answer in P2", "unexpected response: 62 FD 00",
                                   "BlockingSendFailure: Error while sending IsoTP frame",
                                   "BlockingSendTimeout: no end within 47.0 s"])
def test_a_flasher_stall_with_a_resumed_guest_silence_is_repeated_once(
        board, ports, monkeypatch, error):
    fake, made = _fake_board([_POWER_ON, _POWER_ON])
    monkeypatch.setattr(qemu, "Board", fake)
    calls = _fake_flasher(monkeypatch, [(2, _failed_report(error)), (0, {"result": "confirmed"})],
                          silence_s=0.5)

    with pytest.warns(UserWarning, match=r"repeated once: .*stall of the host"):
        assert board.repeat_on_host_stall(lambda: _flash_once(board, ports)) == 0
    assert len(made) == len(calls) == 2
    assert "transfer failed" in (board.dir / "repeated.txt").read_text()


def test_a_stall_wholly_in_the_step_before_the_failed_one_is_repeated_once(
        board, ports, monkeypatch):
    # request_download from 0 to 1.0 s, transfer failed from 1.0 s; the guest paused from 0.1 s
    # to 0.5 s, inside request_download alone: its late frames reach the transfer.
    fake, made = _fake_board([_POWER_ON, _POWER_ON])
    monkeypatch.setattr(qemu, "Board", fake)
    failed = _failed_report("timeout: no answer in P2", previous_s=1.0)
    calls = _fake_flasher(monkeypatch, [(2, failed), (0, {"result": "confirmed"})],
                          silence_s=0.4, silence_at_s=0.1, runs_s=1.1)

    with pytest.warns(UserWarning, match=r"repeated once: .*stall of the host"):
        assert board.repeat_on_host_stall(lambda: _flash_once(board, ports)) == 0
    assert len(made) == len(calls) == 2


@pytest.mark.parametrize("error, silence_s, previous_start_s", [
    ("timeout: no answer in P2", 0.25, 0.0),          # no pause longer than GUEST_SILENCE_S
    ("timeout: no answer in P2", 0.5, 5.0),           # the pause was before the window
    ("negative response: requestOutOfRange", 0.5, 0.0),  # no stall's error
], ids=["short-silence", "silence-before-the-steps", "nrc"])
def test_a_flasher_failure_without_a_stall_is_the_tests_to_judge(
        board, ports, monkeypatch, error, silence_s, previous_start_s):
    fake, made = _fake_board([_POWER_ON, _POWER_ON])
    monkeypatch.setattr(qemu, "Board", fake)
    calls = _fake_flasher(monkeypatch, [(2, _failed_report(error, previous_start_s))],
                          silence_s=silence_s)

    assert board.repeat_on_host_stall(lambda: _flash_once(board, ports)) == 2
    assert len(made) == len(calls) == 1
    assert not (board.dir / "repeated.txt").exists()


def test_a_second_flasher_stall_fails(board, ports, monkeypatch):
    fake, made = _fake_board([_POWER_ON, _POWER_ON])
    monkeypatch.setattr(qemu, "Board", fake)
    stalled = (2, _failed_report("timeout: no answer in P2"))
    _fake_flasher(monkeypatch, [stalled, stalled], silence_s=0.5)

    with pytest.warns(UserWarning, match=r"repeated once"):
        with pytest.raises(pytest.fail.Exception, match=r"step transfer failed .* stall of the "):
            board.repeat_on_host_stall(lambda: _flash_once(board, ports))
    assert len(made) == 2


def test_repeat_on_watchdog_does_not_repeat_a_flasher_stall(board, ports, monkeypatch):
    fake, made = _fake_board([_POWER_ON, _POWER_ON])
    monkeypatch.setattr(qemu, "Board", fake)
    _fake_flasher(monkeypatch, [(2, _failed_report("timeout: no answer in P2"))], silence_s=0.5)

    with pytest.raises(pytest.fail.Exception, match=r"stall of the host"):
        board.repeat_on_watchdog(lambda: _flash_once(board, ports))
    assert len(made) == 1


@pytest.mark.parametrize("console, repeat, expected_starts", [
    (_POWER_ON, "repeat_on_watchdog", ()),
    (_POWER_ON + _REQUESTED, "repeat_on_host_stall", ("REQUESTED",)),
], ids=["power-on", "requested-alone"])
def test_a_failed_block_without_a_watchdog_start_fails_as_it_is(
        board, ports, monkeypatch, console, repeat, expected_starts):
    fake, made = _fake_board([console, console])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    def attempt() -> None:
        with board.bridged(ports):
            raise udsoncan.exceptions.TimeoutException("no answer in P2")

    with pytest.raises(udsoncan.exceptions.TimeoutException):
        getattr(board, repeat)(attempt, expected_starts=expected_starts)
    assert len(made) == 1
    assert not (board.dir / "repeated.txt").exists()


def test_a_start_the_scenario_causes_itself_does_not_rule_out_the_repetition(board, ports,
                                                                             monkeypatch):
    # test_link_cm3.py's ECUReset case through repeat_on_watchdog(): the block fails by its own
    # assertion (no new start's ONLINE), not by a library's timeout as in _failing_once().
    fake, made = _fake_board([_WATCHDOG_AFTER_RESET, _POWER_ON])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    def attempt() -> str:
        with board.bridged(ports):
            if len(made) == 1:
                raise AssertionError("no new start's ONLINE")
        return "passed"

    with pytest.warns(UserWarning, match=r"repeated once: .*host load\?"):
        assert board.repeat_on_watchdog(attempt, expected_starts=("REQUESTED",)) == "passed"
    assert len(made) == 2


def test_a_start_of_a_cause_the_scenario_does_not_name_rules_out_the_repetition(board, ports,
                                                                               monkeypatch):
    fake, made = _fake_board([_WATCHDOG_AFTER_RESET, _POWER_ON])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    def attempt() -> None:
        with board.bridged(ports):
            raise AssertionError("no new start's ONLINE")

    # UnexpectedWatchdog (conftest.py), a pytest failure, in place of the block's assertion.
    with pytest.raises(pytest.fail.Exception, match="a start after a WATCHDOG reset"):
        board.repeat_on_watchdog(attempt)
    assert len(made) == 1
    assert not (board.dir / "repeated.txt").exists()


# ------------------------------------------------------------------ power_on(repeat=True)


def _fake_run(monkeypatch, consoles: list[tuple[str, str]]) -> list[bytes]:
    """qemu.run() whose n-th call shows consoles[n] (how it ended, UART0) and then writes the
    flash file as a start would (a trial's attempt); the flash file each call found."""
    found = []

    def run(boot_elf, flash_file, workdir, timeout, until=None, count=1):
        workdir.mkdir(parents=True, exist_ok=True)   # as qemu.Board makes it
        found.append(flash_file.read_bytes())
        flash_file.write_bytes(b"written by run %d" % len(found))
        ended, console = consoles[len(found) - 1]
        return qemu.RunResult(ended, console, None)

    monkeypatch.setattr(qemu, "run", run)
    return found


@pytest.mark.parametrize("console, expected_starts, expected_fatal", [
    (_WATCHDOG, (), ()),
    # The faulting trial's starts and FATAL lines, which it names, then a WATCHDOG start.
    (_TRIAL_THEN_WATCHDOG, _TRIAL_STARTS, _TRIAL_FATAL),
    # The same with the watchdog reset in the trial's second attempt: fewer than it names.
    (_POWER_ON + _FAULTING_ATTEMPT + _FATAL_WATCHDOG + _WATCHDOG_START, _TRIAL_STARTS,
     _TRIAL_FATAL),
], ids=["alone", "after-a-faulting-trial", "within-a-faulting-trial"])
def test_a_repeated_power_on_runs_once_more_from_the_flash_file_before_it(
        board, monkeypatch, console, expected_starts, expected_fatal):
    board.flash.write_bytes(b"the record before the run")
    found = _fake_run(monkeypatch, [("matched", console), ("matched", _POWER_ON)])

    with pytest.warns(UserWarning, match=r"repeated once: .*host load\?"):
        assert board.power_on("x", repeat=True, expected_starts=expected_starts,
                              expected_fatal=expected_fatal) == _POWER_ON
    assert found == [b"the record before the run"] * 2
    assert (board.dir / "run1" / "flash.bin").read_bytes() == b"written by run 1"
    assert board.runs == 2 and (board.dir / "repeated.txt").exists()


@pytest.mark.parametrize("consoles, repeat, expected_starts, expected_fatal", [
    # Not asked for: power_on() as before.
    ([("matched", _WATCHDOG)], False, (), ()),
    # Another FATAL line beside the watchdog's, and a start the scenario does not name.
    ([("matched", _POWER_ON + "FATAL hard fault: pc 0x21004ef8\n" + _FATAL_WATCHDOG
       + _WATCHDOG_START)], True, (), ()),
    ([("matched", _POWER_ON + _IMAGE_FAULT + _FATAL_WATCHDOG + _WATCHDOG_START)], True, (), ()),
    # A faulting trial's run with a fourth UsageFault, node A's own (a defect), and one whose
    # first FATAL line is of another kind than the trial names: their starts alone would pass.
    ([("matched", _POWER_ON + _FAULTING_ATTEMPT * 3
       + "FATAL UsageFault: cfsr 0x00010000 hfsr 0x00000000 pc 0x21004ef8\n" + _FATAL_WATCHDOG
       + _WATCHDOG_START)], True, _TRIAL_STARTS, _TRIAL_FATAL),
    ([("matched", _POWER_ON + "FATAL HardFault: hfsr 0x40000000 pc 0x21102374\n" + _IMAGE_FAULT
       + _FATAL_WATCHDOG + _WATCHDOG_START)], True, _TRIAL_STARTS, _TRIAL_FATAL),
    # A run that failed with no WATCHDOG start is the test's own failure.
    ([("timeout", _POWER_ON)], True, (), ()),
    # A second WATCHDOG start fails.
    ([("matched", _WATCHDOG), ("matched", _WATCHDOG)], True, (), ()),
], ids=["not-asked", "another-fatal-line", "a-start-not-named", "a-fatal-line-more",
        "a-fatal-line-of-another-kind", "no-watchdog", "twice"])
def test_a_power_on_is_not_repeated_beside_what_the_rule_allows(
        board, monkeypatch, consoles, repeat, expected_starts, expected_fatal):
    board.flash.write_bytes(b"the record before the run")
    found = _fake_run(monkeypatch, consoles)
    named = {"repeat": repeat, "expected_starts": expected_starts,
             "expected_fatal": expected_fatal}

    with pytest.raises(pytest.fail.Exception):
        if len(consoles) == 2:   # the first run is repeated, with its warning
            with pytest.warns(UserWarning, match=r"repeated once"):
                board.power_on("x", **named)
        else:
            board.power_on("x", **named)
    assert len(found) == len(consoles)
    assert (board.dir / "repeated.txt").exists() == (len(consoles) == 2)


def test_a_power_on_that_expects_a_watchdog_start_is_not_repeated_for_one(board, monkeypatch):
    board.flash.write_bytes(b"the record before the run")
    found = _fake_run(monkeypatch, [("matched", _WATCHDOG)])

    with pytest.raises(AssertionError, match="not repeated"):
        board.power_on("x", watchdog_expected=True, repeat=True)
    assert found == []
