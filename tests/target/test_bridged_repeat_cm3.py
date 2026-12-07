# SPDX-License-Identifier: MIT
"""TargetBoard.bridged() and repeat_on_watchdog() (conftest.py, TIMES), with fakes for QEMU and
the bridge: a start after a WATCHDOG reset that the scenario does not cause turns any failure of
the block into UnexpectedWatchdog, which repeat_on_watchdog() repeats the run once for. Not only
an assertion: a node reset while a test talks UDS to it surfaces as udsoncan's TimeoutException
(fcn_tools.diag's P2client of 1 s is shorter than a restart), and the run must be repeated for
that too. A failure with no such start is the test's own, and stays as it is. A scenario that
resets the node itself (test_link_cm3.py's ECUReset) names its own start's cause, which then does
not rule the repetition out; a start of a cause it does not name still does.

No QEMU runs here; the module is in tests/target because the `board` fixture is.
"""
from __future__ import annotations

import pytest
import udsoncan.exceptions

from fcn_tools import canbridge, qemu

pytestmark = pytest.mark.target

_POWER_ON = "I boot: fcn_boot 1.0.0 starting: reset cause POWER_ON\n"
#: A first attempt's console: the power-on, the watchdog's FATAL line, a start after it.
_WATCHDOG = (_POWER_ON + "FATAL watchdog: pc 0x21004ef8\n"
             + "I boot: fcn_boot 1.0.0 starting: reset cause WATCHDOG\n")


class _FakeBridge:
    """canbridge.Bridge's face that bridged() uses: connected at once."""

    def __init__(self, spec: str, path) -> None:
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


def test_a_failed_block_without_a_watchdog_start_fails_as_it_is(board, ports, monkeypatch):
    fake, made = _fake_board([_POWER_ON, _POWER_ON])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    def attempt() -> None:
        with board.bridged(ports):
            raise udsoncan.exceptions.TimeoutException("no answer in P2")

    with pytest.raises(udsoncan.exceptions.TimeoutException):
        board.repeat_on_watchdog(attempt)
    assert len(made) == 1
    assert not (board.dir / "repeated.txt").exists()


#: A first attempt's console in a scenario that resets the node itself (an ECUReset): the start
#: it requested, then the watchdog's FATAL line and a start after it.
_REQUESTED_THEN_WATCHDOG = (_POWER_ON + "I boot: fcn_boot 1.0.0 starting: reset cause REQUESTED\n"
                            + _WATCHDOG[len(_POWER_ON):])


def test_a_start_the_scenario_causes_itself_does_not_rule_out_the_repetition(board, ports,
                                                                             monkeypatch):
    fake, made = _fake_board([_REQUESTED_THEN_WATCHDOG, _POWER_ON])
    monkeypatch.setattr(canbridge, "Bridge", _FakeBridge)
    monkeypatch.setattr(qemu, "Board", fake)

    def attempt() -> str:
        with board.bridged(ports):
            if len(made) == 1:
                raise AssertionError("no new start's ONLINE")
        return "passed"

    with pytest.warns(UserWarning, match=r"repeated once: .*host load\?"):
        assert board.repeat_on_watchdog(attempt, expected=("REQUESTED",)) == "passed"
    assert len(made) == 2


def test_a_start_of_a_cause_the_scenario_does_not_name_rules_out_the_repetition(board, ports,
                                                                               monkeypatch):
    fake, made = _fake_board([_REQUESTED_THEN_WATCHDOG, _POWER_ON])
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
