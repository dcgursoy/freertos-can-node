# SPDX-License-Identifier: MIT
"""fcn_tools.flasher and fcn_tools.diag without a node: the blocks of a download, the boot
information record, the request timeouts from the part's maximum times, and the programming
sequence against a fake UDS client that answers as the node's server does (lib/uds/uds.h) or as
the test makes it answer: the steps in their order, the report, a refusal, a trial that confirmed
itself before the routine, an answer of the old image while the node resets (also one that runs as
a trial itself) and a negative response then, answers udsoncan finds unexpected or invalid and
errors of the bus, each a failed step with its report, an error closing the bus after the
sequence, also with its report, and the exit statuses of the command line. And the wait for the
trial with udsoncan's own client against a node that restarts, on a clock of the test's: the first
request one poll interval after the reset, never a wait of P2client, one wait for an answer still
due when none is, and a late answer taken by the next request with every one still due taken
before read_version. And --slow-link, each of its two waits with a case that fails without it: a
TransferData request to a node behind a slow link (can-isotp's stack on a UDP bus, taking a frame
every 9 ms) outlasts P2client unless P2client starts after the send, and a trial that answers
each 22 FD 00 120 ms late fails read_version unless each answer is awaited 0.5 s; with it, a
flow control that never comes fails the step as a send failure, and a send to a stack that an
error of the bus ended fails it within the send's bound. And the linked-slot check of an
mps2-an385 image (--slot-a/--slot-b, --check-linked-slot), against a node on a UDP bus that
answers 22 FD 00 and refuses the erase: a swapped pair is refused at linked_slot before any
erase request (through tester.run_flasher() without an IMAGE), a correct pair goes on to the
erase with the target slot's image, and the system tests' random "data-mps2" image reaches the
erase without the option and stops at linked_slot with it; arguments that do not go together
(on the command line and in flash()) and host images are refused before the bus is opened, a
file shorter than its header says is checked at the header's size, as lib/bootimg checks it,
the bytes missing as erased flash, and a header size no slot holds at a slot's size, in a
process that cannot allocate the header's. The report of a single IMAGE names it also when the
sequence ends at boot_info. The node itself is the system tests' (tests/system/test_download.py)."""
from __future__ import annotations

import contextlib
import errno
import json
import random
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import can
import isotp
import pytest
import udsoncan
import udsoncan.client
import udsoncan.connections
from udsoncan.exceptions import (InvalidResponseException, NegativeResponseException,
                                 TimeoutException, UnexpectedResponseException)

from fcn_tools import bus as bus_module
from fcn_tools import diag, flasher, paths, tester
from fcn_tools import image as image_format
from fcn_tools.bench import DATA_SEED
from fcn_tools.ports import PortAllocator
from test_image import m3_payload


def boot_info_bytes(slot: int, mode: int, attempt: int, state: int, version: int,
                    handoff: bool = True) -> bytes:
    """DID 0xFD00 as lib/uds encodes it (layout 1)."""
    return bytes([1, 1 if handoff else 0, slot if handoff else 0xFF, mode if handoff else 0,
                  attempt, state, 0, 0xFF]) + (version if handoff else 0).to_bytes(4, "big")


def test_the_blocks_carry_max_length_minus_two_bytes_and_the_counter_wraps():
    blocks = flasher.plan_blocks(1024 * 300 + 5, 1026)
    assert len(blocks) == 301
    assert blocks[0] == (1, 0, 1024)
    assert blocks[254] == (255, 254 * 1024, 1024)
    assert blocks[255] == (0, 255 * 1024, 1024)       # 0xFF wraps to 0x00
    assert blocks[256] == (1, 256 * 1024, 1024)
    assert blocks[-1] == (301 & 0xFF, 300 * 1024, 5)
    assert flasher.plan_blocks(1024, 1026) == [(1, 0, 1024)]
    assert flasher.plan_blocks(1025, 1026) == [(1, 0, 1024), (2, 1024, 1)]
    with pytest.raises(ValueError):
        flasher.plan_blocks(10, 2)


def test_the_boot_information_record_is_decoded_as_lib_uds_writes_it():
    info = diag.decode_boot_info(boot_info_bytes(1, 2, 1, 1, 0x01020003))
    assert (info.handoff, info.slot, info.mode, info.attempt, info.confirm_state,
            info.image_version) == (True, "B", "trial", 1, "WAITING", "1.2.3")
    none = diag.decode_boot_info(boot_info_bytes(0, 0, 0, 0, 0, handoff=False))
    assert (none.handoff, none.slot, none.mode, none.image_version) == (False, None, None, None)
    assert none.confirm_state == "NOT_NEEDED"
    with pytest.raises(ValueError):
        diag.decode_boot_info(bytes(11))
    with pytest.raises(ValueError):
        diag.decode_boot_info(bytes([2]) + bytes(11))
    assert diag.version_text(0x01FF1234) == "1.255.4660"


def test_the_request_timeouts_allow_the_parts_maximum_times():
    # 240,272 bytes: 59 sectors of 4 KiB at 400 ms, the BEGIN record (a sector erase and three
    # page programs at their maximum), and the hosts' margin.
    assert diag.erase_timeout_s(240272) == pytest.approx(59 * 0.4 + 0.409 + 10.0)
    assert diag.check_timeout_s(240272) == pytest.approx((240272 // 64 + 8) * 0.0001 + 0.409
                                                         + 10.0)
    assert diag.write_timeout_s(1024) == pytest.approx(5 * 0.003 + 10.0)
    # P2*client allows the node's P2*server; responsePending comes every 2 s.
    assert diag.P2_STAR_CLIENT_S > diag.P2_STAR_SERVER_S > diag.PENDING_EVERY_S


def _negative(service, code: int) -> NegativeResponseException:
    return NegativeResponseException(udsoncan.Response(service=service, code=code))


class FakeConnection:
    """The client's connection, for what the flasher does to it: each send's data and timeout."""

    def __init__(self) -> None:
        self.sent: list[tuple[bytes, float | None]] = []

    def send(self, data, timeout=None):
        self.sent.append((bytes(data), timeout))


class FakeClient:
    """Answers the flasher's requests as the node does; `answers` changes what one request
    answers: name -> a callable (raising or returning)."""

    def __init__(self, running: str = "A", version: int = 0x01010000) -> None:
        self.calls: list[tuple] = []
        self.config = {"request_timeout": 10.0}
        self.running = running
        self.version = version
        self.reset_done = False
        self.confirmed = False
        self.old_answers_after_reset = 0
        self.answers: dict = {}
        self.received = bytearray()
        self.conn = FakeConnection()

    def set_config(self, key, value):
        self.config[key] = value

    def _answer(self, name, default):
        self.calls.append((name, self.config["request_timeout"]))
        action = self.answers.get(name)
        return action() if action is not None else default()

    def change_session(self, session):
        return self._answer(f"session_{session}", lambda: SimpleNamespace())

    def read_data_by_identifier(self, did):
        def default():
            if did == diag.DID_BOOT_INFO:
                if self.reset_done and self.old_answers_after_reset > 0:
                    self.old_answers_after_reset -= 1
                    raw = boot_info_bytes(0, 1, 0, 0, 0x01000000)     # the old image
                elif self.reset_done:
                    raw = boot_info_bytes(1, 2, 1, 3 if self.confirmed else 1, self.version)
                else:
                    raw = boot_info_bytes("AB".index(self.running), 1, 0, 0, 0x01000000)
                return SimpleNamespace(service_data=SimpleNamespace(values={did: raw}))
            return SimpleNamespace(service_data=SimpleNamespace(
                values={did: diag.version_text(self.version)}))
        return self._answer(f"did_{did:04X}", default)

    def start_routine(self, rid, data=None):
        def default():
            if rid == diag.RID_CONFIRM_TRIAL:
                self.confirmed = True
            return SimpleNamespace(service_data=SimpleNamespace(routine_status_record=b"\x00\x00"))
        self.calls.append(("routine_data", data))
        return self._answer(f"routine_{rid:04X}", default)

    def request_download(self, location):
        self.calls.append(("location", location.address, location.memorysize))
        assert (location.address_format, location.memorysize_format) == (32, 32)  # ALFID 0x44
        return self._answer("download",
                            lambda: SimpleNamespace(service_data=SimpleNamespace(max_length=1026)))

    def transfer_data(self, counter, data):
        self.received += data
        return self._answer(f"transfer_{counter}", lambda: SimpleNamespace())

    def request_transfer_exit(self):
        return self._answer("exit", lambda: SimpleNamespace())

    def ecu_reset(self, reset_type):
        def default():
            self.reset_done = True
            return SimpleNamespace()
        return self._answer(f"reset_{reset_type}", default)


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()

    @contextlib.contextmanager
    def connect(spec, **kwargs):
        client.spec = spec
        client.connect_kwargs = kwargs
        yield client

    monkeypatch.setattr(diag, "connect", connect)
    monkeypatch.setattr(flasher, "TRIAL_POLL_S", 0.0)
    return client


@pytest.fixture
def image_file(tmp_path) -> Path:
    payload = bytes((i * 7) & 0xFF for i in range(3000))
    path = tmp_path / "node-1.1.0.img"
    path.write_bytes(image_format.pack(payload, image_format.parse_version("1.1.0"),
                                       image_format.TARGETS["host"]))
    return path


def test_the_sequence_writes_the_image_into_the_other_slot_and_confirms_it(fake, image_file):
    report = flasher.flash("udp:1", image_file).as_json()
    names = [step["name"] for step in report["steps"]]
    assert names == ["boot_info", "default_session", "extended_session", "programming_session",
                     "erase", "request_download", "transfer", "transfer_exit", "check",
                     "ecu_reset", "wait_for_trial", "read_version", "extended_session_trial",
                     "confirm", "boot_info_confirmed"]
    assert all(step["ok"] for step in report["steps"])
    assert report["result"] == "confirmed" and report["confirmed_by"] == "routine"
    size = image_file.stat().st_size
    assert (report["slot"], report["address"]) == ("B", 0x102000)
    assert ("location", 0x102000, size) in fake.calls
    assert ("routine_data", bytes([0x44]) + (0x102000).to_bytes(4, "big")
            + size.to_bytes(4, "big")) in fake.calls
    assert bytes(fake.received) == image_file.read_bytes()
    assert report["blocks"] == len(report["blocks_s"]) == -(-size // 1024)
    # The erase and the check wait as long as the part can take at its maximum times.
    timeouts = dict(fake.calls[i] for i in range(len(fake.calls)) if len(fake.calls[i]) == 2
                    and isinstance(fake.calls[i][1], float))
    assert timeouts["routine_FF00"] == pytest.approx(diag.erase_timeout_s(size))
    assert timeouts["routine_FF01"] == pytest.approx(diag.check_timeout_s(size))
    # Each block waits for its own data only, the last one for what is left: with the whole
    # image's bound a node that stalls in a block would be found later.
    assert [timeouts[f"transfer_{counter}"] for counter in range(1, report["blocks"] + 1)] == \
        pytest.approx([diag.write_timeout_s(1024)] * (size // 1024)
                      + [diag.write_timeout_s(size % 1024)])
    assert fake.config["request_timeout"] == 10.0          # put back after each
    assert report["schema"] == "fcn.flash_report/1"
    assert report["image"]["version"] == "1.1.0" and report["image"]["size"] == size
    json.dumps(report)


def test_a_slot_running_b_is_updated_in_a(fake, image_file):
    fake.running = "B"
    report = flasher.flash("udp:1", image_file, reset=False).as_json()
    assert (report["slot"], report["address"], report["result"]) == ("A", 0x2000, "committed")
    assert "ecu_reset" not in [step["name"] for step in report["steps"]]


def test_a_refused_erase_ends_the_sequence_with_its_nrc(fake, image_file):
    def refuse():
        raise _negative(udsoncan.services.RoutineControl, 0x22)
    fake.answers["routine_FF00"] = refuse
    report = flasher.flash("udp:1", image_file).as_json()
    assert report["result"] == "failed" and report["failed_step"] == "erase"
    erase = report["steps"][-1]
    assert (erase["name"], erase["ok"], erase["nrc"]) == ("erase", False, 0x22)
    assert erase["nrc_name"] == "ConditionsNotCorrect"


def test_a_timeout_is_reported_as_one(fake, image_file):
    def silent():
        raise TimeoutException("P2* timeout")
    fake.answers["exit"] = silent
    report = flasher.flash("udp:1", image_file).as_json()
    assert report["failed_step"] == "transfer_exit"
    assert report["steps"][-1]["error"].startswith("timeout")


def test_a_trial_that_confirmed_itself_first_counts_as_confirmed_by_the_node(fake, image_file):
    def already():
        fake.confirmed = True
        raise _negative(udsoncan.services.RoutineControl, 0x22)
    fake.answers["routine_F000"] = already
    report = flasher.flash("udp:1", image_file).as_json()
    assert report["result"] == "confirmed" and report["confirmed_by"] == "node"
    confirm = [step for step in report["steps"] if step["name"] == "confirm"][0]
    assert confirm["ok"] and confirm["nrc"] == 0x22 and "confirmed itself" in confirm["outcome"]


def test_a_refused_confirm_of_a_trial_that_is_not_confirmed_fails(fake, image_file):
    def refuse():
        raise _negative(udsoncan.services.RoutineControl, 0x22)
    fake.answers["routine_F000"] = refuse
    report = flasher.flash("udp:1", image_file).as_json()
    assert report["result"] == "failed" and report["failed_step"] == "confirm_check"


def test_answers_of_the_old_image_after_the_reset_are_not_the_trial(fake, image_file):
    fake.old_answers_after_reset = 3
    report = flasher.flash("udp:1", image_file).as_json()
    assert report["result"] == "confirmed"
    asked = [call for call in fake.calls if call[0] == "did_FD00"]
    assert len(asked) == 1 + 4 + 1      # before, three old answers and the trial's, after


def _boot_info_answers(fake: FakeClient, *answers: bytes | Exception) -> None:
    """The fake's answers to 22 FD 00, in their order: a record, or the exception raised."""
    left = iter(answers)

    def answer():
        given = next(left)
        if isinstance(given, Exception):
            raise given
        return SimpleNamespace(service_data=SimpleNamespace(values={diag.DID_BOOT_INFO: given}))
    fake.answers["did_FD00"] = answer


def test_an_old_image_that_runs_as_a_trial_itself_is_not_the_trial(fake, image_file):
    # The image before the reset came by an update too, and no reset followed: it runs in slot A
    # as a trial, CONFIRMED. Its mode alone does not tell it from the new trial; its slot does.
    old = boot_info_bytes(0, 2, 1, 3, 0x01000000)
    _boot_info_answers(fake, old, old, boot_info_bytes(1, 2, 1, 1, 0x01010000),
                       boot_info_bytes(1, 2, 1, 3, 0x01010000))
    report = flasher.flash("udp:1", image_file).as_json()
    trial = report["boot_info_trial"]
    assert (trial["slot"], trial["mode"], trial["image_version"]) == ("B", "trial", "1.1.0")
    assert report["result"] == "confirmed"


def test_a_negative_response_while_waiting_for_the_trial_is_not_yet(fake, image_file):
    # busyRepeatRequest (lib/uds/uds.h, check 1): the node still processes an earlier request.
    # The next poll finds the trial.
    _boot_info_answers(fake, boot_info_bytes(0, 1, 0, 0, 0x01000000),
                       _negative(udsoncan.services.ReadDataByIdentifier, 0x21),
                       boot_info_bytes(1, 2, 1, 1, 0x01010000),
                       boot_info_bytes(1, 2, 1, 3, 0x01010000))
    report = flasher.flash("udp:1", image_file).as_json()
    assert (report["result"], report["failed_step"]) == ("confirmed", None)
    assert report["boot_info_trial"]["slot"] == "B"


def test_no_trial_within_the_wait_fails_wait_for_trial(fake, image_file):
    fake.old_answers_after_reset = 10**6
    report = flasher.flash("udp:1", image_file, trial_wait_s=0.05).as_json()
    assert report["failed_step"] == "wait_for_trial"


class Clock:
    """A clock that only the test moves, with time.monotonic() and time.sleep() of its own."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(seconds, 0.0)


class RestartingNode(udsoncan.connections.BaseConnection):
    """The node from the ECUReset's answer on (time 0 of `clock`), at the level of UDS payloads,
    under udsoncan's own client: nothing on the bus until `up_at` (a request sent before then
    reaches no node); then every request is answered, in the order of the requests (app/diag.h,
    RESPONSES), `turnaround` after the later of the request, `answers_from` (the trial's
    diagnostic task held up until then) and the answer before it. 22 FD 00 answers the trial's
    boot information (slot B, attempt 1, WAITING, 1.1.0) and 22 F1 89 its version. What has
    arrived is dropped by empty_rxqueue(), as can-isotp's receive queue is cleared."""

    def __init__(self, clock: Clock, up_at: float, answers_from: float = 0.0,
                 turnaround: float = 0.002) -> None:
        super().__init__("restarting node")
        self.clock = clock
        self.up_at = up_at
        self.answers_from = answers_from
        self.turnaround = turnaround
        self.free_at = 0.0
        self.due: list[tuple[float, bytes]] = []      # (arrival, answer), in their order
        self.requests: list[tuple[float, bytes]] = []
        self.waits: list[float] = []                  # the timeout of every wait for an answer
        self.opened = False

    def open(self) -> RestartingNode:
        self.opened = True
        return self

    def close(self) -> None:
        self.opened = False

    def is_open(self) -> bool:
        return self.opened

    def empty_txqueue(self) -> None:
        pass

    def empty_rxqueue(self) -> None:
        self.due = [(at, answer) for at, answer in self.due if at > self.clock.now]

    def specific_send(self, payload: bytes, timeout: float | None = None) -> None:
        now = self.clock.now
        request = bytes(payload)
        self.requests.append((now, request))
        if now < self.up_at:
            return
        self.free_at = max(now, self.answers_from, self.free_at) + self.turnaround
        if request == bytes([0x22, 0xFD, 0x00]):
            answer = request[1:3] + boot_info_bytes(1, 2, 1, 1, 0x01010000)
        elif request == bytes([0x22, 0xF1, 0x89]):
            answer = request[1:3] + b"1.1.0"
        else:
            raise AssertionError(f"not a request of this test: {request.hex(' ')}")
        self.due.append((self.free_at, bytes([0x62]) + answer))

    def specific_wait_frame(self, timeout: float | None = None) -> bytes | None:
        assert timeout is not None
        self.waits.append(timeout)
        if self.due and self.due[0][0] <= self.clock.now + timeout:
            at, answer = self.due.pop(0)
            self.clock.now = max(self.clock.now, at)
            return answer
        self.clock.now += timeout
        raise TimeoutException(f"no answer within {timeout} s")


@pytest.fixture
def clock(monkeypatch) -> Clock:
    """The test's clock for the flasher and for udsoncan's client (its request timeouts)."""
    now = Clock()
    monkeypatch.setattr(flasher, "time", now)
    monkeypatch.setattr(udsoncan.client, "time", now)
    return now


def _wait_and_read_version(node: RestartingNode,
                           trial_poll_timeout_s: float = flasher.TRIAL_POLL_TIMEOUT_S
                           ) -> tuple[diag.BootInfo, float, list[float], str]:
    """wait_for_trial from the ECUReset's answer (time 0), as the flasher makes it; what it
    found, the time it took, its waits for an answer, and what read_version gets after it."""
    with udsoncan.client.Client(node, config=diag.client_config()) as client:
        found = flasher._wait_for_trial(client, "B", flasher.TRIAL_WAIT_S, trial_poll_timeout_s)
        took, waits = node.clock.now, list(node.waits)
        return found, took, waits, diag.read_version(client)


@pytest.mark.parametrize("up_at, polls, took", [
    # The trial up 5 ms after the reset: the first request, one interval after it, finds it.
    (0.005, 1, flasher.TRIAL_POLL_S + 0.002),
    # Up after 120 ms: the first request reaches no node and waits P2server, the second finds
    # the trial an interval later, and the step waits P2server for an answer still due.
    (0.120, 2, 2 * flasher.TRIAL_POLL_S + 2 * diag.P2_SERVER_S + 0.002),
    # Up after 200 ms: two requests reach no node and the third finds the trial. No answer is
    # due, and the step waits P2server for one only once, not once per unanswered request.
    (0.200, 3, 3 * flasher.TRIAL_POLL_S + 3 * diag.P2_SERVER_S + 0.002),
], ids=["restart-5ms", "restart-120ms", "restart-200ms"])
def test_wait_for_trial_asks_every_poll_interval_and_never_waits_p2client(clock, up_at, polls,
                                                                          took):
    node = RestartingNode(clock, up_at=up_at)
    found, elapsed, waits, version = _wait_and_read_version(node)
    assert (found.slot, found.mode, found.attempt, found.confirm_state) == ("B", "trial", 1,
                                                                         "WAITING")
    assert version == "1.1.0"
    asked = [at for at, request in node.requests if request == bytes([0x22, 0xFD, 0x00])]
    assert len(asked) == polls
    assert asked[0] == pytest.approx(flasher.TRIAL_POLL_S)   # not at once: no node is there
    # Every wait of the step for an answer is the node's P2server, none P2client: the step is
    # the restart rounded up to the poll (at most a period of P2server and the interval beyond
    # it), one request, and P2server for an answer still due; not the second of P2client.
    assert waits and all(wait == pytest.approx(diag.P2_SERVER_S) for wait in waits)
    assert elapsed == pytest.approx(took)
    assert elapsed < (up_at + diag.P2_SERVER_S + flasher.TRIAL_POLL_S + node.turnaround
                      + diag.P2_SERVER_S) < diag.P2_CLIENT_S


def test_a_late_answer_is_taken_by_the_next_request_and_the_one_still_due_before_read_version(
        clock):
    # The trial's receive path is up after 10 ms, its diagnostic task only after 180 ms: the
    # first request (at 50 ms) gets no answer within P2server; its answer comes at 182 ms, while
    # the second request (at 150 ms) waits, and is taken as the second's (the same request,
    # 22 FD 00); the second's own answer follows at 184 ms.
    node = RestartingNode(clock, up_at=0.010, answers_from=0.180)
    found, elapsed, _, version = _wait_and_read_version(node)
    assert (found.slot, found.mode) == ("B", "trial")
    assert [request.hex(" ") for _, request in node.requests] == ["22 fd 00"] * 2 + ["22 f1 89"]
    # The step ended only with the second answer taken: read_version got its own answer, and
    # nothing is left.
    assert elapsed == pytest.approx(0.184)
    assert version == "1.1.0" and node.due == []


def test_every_answer_still_due_is_taken_before_read_version(clock):
    # As above, with the diagnostic task held up until 280 ms, over two polls: the requests at 50
    # and 150 ms go unanswered, the third (at 250 ms) takes the first one's answer at 282 ms, and
    # two are still due, at 284 and 286 ms. One left over would be read_version's answer.
    node = RestartingNode(clock, up_at=0.010, answers_from=0.280)
    found, elapsed, _, version = _wait_and_read_version(node)
    assert (found.slot, found.mode) == ("B", "trial")
    assert [request.hex(" ") for _, request in node.requests] == ["22 fd 00"] * 3 + ["22 f1 89"]
    assert elapsed == pytest.approx(0.286)
    assert version == "1.1.0" and node.due == []


@pytest.mark.parametrize("answers_from", [0.0, 0.600], ids=["answers-120ms-late",
                                                            "held-600ms-then-120ms-late"])
def test_slow_link_waits_for_a_late_trial_answer_that_the_hosts_poll_misses(clock, answers_from):
    # Each 22 FD 00 answered 120 ms after its request (the test's own figure: a multi-frame
    # answer crosses a slow link twice, its flow control coming back from the tester). In the
    # second case the trial's diagnostic task is held up until 600 ms, so that a request goes
    # unanswered even with --slow-link and its answer is due after the one that finds the trial.
    def run(trial_poll_timeout_s: float) -> tuple[RestartingNode, tuple]:
        clock.now = 0.0
        node = RestartingNode(clock, up_at=0.0, answers_from=answers_from, turnaround=0.120)
        return node, _wait_and_read_version(node, trial_poll_timeout_s)

    # The host's 50 ms: an answer comes after its request's wait and after the drain's, and
    # read_version gets a 62 FD 00 for its 22 F1 89 (a failed update, never a wrong version).
    with pytest.raises(UnexpectedResponseException):
        run(flasher.TRIAL_POLL_TIMEOUT_S)
    # --slow-link's wait takes each answer in time, the drained one included.
    node, (found, _, waits, version) = run(flasher.SLOW_LINK_TRIAL_POLL_TIMEOUT_S)
    assert (found.slot, found.mode) == ("B", "trial")
    assert version == "1.1.0" and node.due == []
    assert waits and all(wait == flasher.SLOW_LINK_TRIAL_POLL_TIMEOUT_S for wait in waits)
    asked = [request for _, request in node.requests if request == bytes([0x22, 0xFD, 0x00])]
    assert len(asked) == (1 if answers_from == 0.0 else 2)


class SlowLinkNode:
    """The node behind a slow link, on a UDP bus: can-isotp's stack with the node's flow control
    (block size 16, STmin 0: app/diag.h) that takes each frame it receives `per_frame_s` after
    the one before, as a link carrying one frame per `per_frame_s` hands them on. It answers
    TransferData (36 <counter> ...) with 76 <counter> as soon as the request is complete."""

    class _Stack(isotp.CanStack):
        def __init__(self, bus: can.BusABC, per_frame_s: float, **kwargs) -> None:
            self.per_frame_s = per_frame_s
            self.last_taken: float | None = None
            super().__init__(bus, **kwargs)

        def _rx_canbus(self, timeout: float) -> isotp.CanMessage | None:
            message = super()._rx_canbus(timeout)
            if message is not None:
                now = time.monotonic()
                due = now if self.last_taken is None else max(now,
                                                              self.last_taken + self.per_frame_s)
                time.sleep(due - now)
                self.last_taken = due
            return message

    def __init__(self, spec: str, per_frame_s: float) -> None:
        self.bus = bus_module.open_bus(spec)
        address = isotp.Address(isotp.AddressingMode.Normal_11bits, txid=diag.RESPONSE_ID,
                                rxid=diag.REQUEST_ID)
        self.stack = self._Stack(self.bus, per_frame_s, address=address,
                                 params=dict(diag.ISOTP_PARAMS, blocksize=16, stmin=0))
        self.requests: list[bytes] = []
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self) -> None:
        while not self._stopping.is_set():
            request = self.stack.recv(block=True, timeout=0.05)
            if request is None:
                continue
            self.requests.append(bytes(request))
            answer = self.answer(bytes(request))
            if answer is not None:
                self.stack.send(answer)

    def answer(self, request: bytes) -> bytes | None:
        return bytes([0x76, request[1]]) if request[0] == 0x36 else None

    def __enter__(self) -> SlowLinkNode:
        self.stack.start()
        self._thread.start()
        return self

    def __exit__(self, *_) -> None:
        self._stopping.set()
        self._thread.join()
        self.stack.stop()
        self.bus.shutdown()


@pytest.fixture
def udp_spec() -> Iterator[str]:
    """A UDP bus that only this test uses."""
    ports = PortAllocator().take()
    try:
        yield f"udp:{ports.bus}"
    finally:
        ports.release()


def _connect(spec: str, slow_link: bool):
    """The connection as flasher.flash() opens it, with or without --slow-link."""
    return flasher.connect(spec, slow_link)


@pytest.mark.parametrize("slow_link", [False, True], ids=["host-default", "slow-link"])
def test_slow_link_starts_p2client_after_a_long_request_is_sent(udp_spec, slow_link):
    # 147 frames (a FF and 146 CFs) taken 9 ms apart (the test's own figure) reach the node at
    # least 1.31 s after the first: longer than P2client (1 s) if it starts when a non-blocking
    # send returns, before the first frame is out. With the send blocking until the last frame
    # is out, only the last block (2 CFs) and the node's answer are left for P2client.
    data = bytes(range(256)) * 4
    request = bytes([0x36, 0x01]) + data
    with SlowLinkNode(udp_spec, per_frame_s=0.009) as node, \
            _connect(udp_spec, slow_link) as client:
        def transfer():
            # As the flasher's transfer step makes each block.
            return flasher._timed(client, diag.write_timeout_s(len(data)),
                                  lambda: client.transfer_data(1, data))
        if slow_link:
            response = transfer()
            assert response.service_data.sequence_number_echo == 1
        else:
            with pytest.raises(TimeoutException, match="P2 timeout"):
                transfer()
            # The request was whole and the node answered: only P2client was too short.
            deadline = time.monotonic() + 5.0
            while not node.requests and time.monotonic() < deadline:
                time.sleep(0.01)
        assert node.requests == [request]


@pytest.mark.parametrize("slow_link", [False, True], ids=["host-default", "slow-link"])
def test_a_flow_control_that_never_comes_fails_the_step_and_with_slow_link_as_a_send_failure(
        udp_spec, slow_link):
    # A participant that never answers: the FF's flow control does not come within N_Bs (1 s).
    # With --slow-link can-isotp ends the blocking send with BlockingSendFailure; the step fails
    # with its record and the error's type, as for any other error of the transport.
    silent = bus_module.open_bus(udp_spec)
    report = flasher.Report(can=udp_spec, image={})
    try:
        with _connect(udp_spec, slow_link) as client:
            with pytest.raises(flasher.StepFailed) as failed:
                flasher.run_step(report, "transfer", lambda: client.transfer_data(1, bytes(1024)))
    finally:
        silent.shutdown()
    record = report.steps[-1]
    assert (record["name"], record["ok"]) == ("transfer", False)
    if slow_link:
        assert isinstance(failed.value.__cause__, isotp.errors.BlockingSendFailure)
        assert record["error"] == "BlockingSendFailure: Error while sending IsoTP frame"
    else:
        assert isinstance(failed.value.__cause__, TimeoutException)
        assert record["error"].startswith("timeout: ") and "P2 timeout" in record["error"]


def test_slow_link_is_given_to_the_connection_and_the_trial_poll_and_said_in_the_report(
        fake, image_file, tmp_path, capsys):
    path = tmp_path / "report.json"
    assert flasher.main(["--can", "udp:1", "--report", str(path), "--slow-link",
                         str(image_file)]) == 0
    report = json.loads(path.read_text())
    assert report["result"] == "confirmed"
    assert fake.connect_kwargs == {"isotp_params": {"blocking_send": True}}
    assert (report["slow_link"], report["trial_poll_timeout_s"]) == (True, 0.5)
    # boot_info, the poll after the reset, boot_info_confirmed: only the poll waits 0.5 s.
    assert [call[1] for call in fake.calls if call[0] == "did_FD00"] == [10.0, 0.5, 10.0]
    # A send the client makes (with no timeout) is bounded; a timeout given is kept.
    fake.conn.send(b"\x3e\x00")
    fake.conn.send(b"\x3e\x00", timeout=2.0)
    assert fake.conn.sent == [(b"\x3e\x00", flasher.SLOW_LINK_SEND_TIMEOUT_S),
                              (b"\x3e\x00", 2.0)]

    # Without it: the host's flasher, its connection and its report as before.
    fake.calls.clear()
    fake.reset_done = fake.confirmed = False
    fake.conn = FakeConnection()
    assert flasher.main(["--can", "udp:1", "--report", str(path), str(image_file)]) == 0
    report = json.loads(path.read_text())
    assert fake.connect_kwargs == {}
    assert "slow_link" not in report and "trial_poll_timeout_s" not in report
    assert [call[1] for call in fake.calls if call[0] == "did_FD00"] == [
        10.0, flasher.TRIAL_POLL_TIMEOUT_S, 10.0]
    fake.conn.send(b"\x3e\x00")
    assert fake.conn.sent == [(b"\x3e\x00", None)]


def test_a_trial_poll_timeout_given_to_flash_is_its_poll_wait_and_said_in_the_report(
        fake, image_file):
    report = flasher.flash("udp:1", image_file, trial_poll_timeout_s=0.2).as_json()
    assert report["result"] == "confirmed"
    assert fake.connect_kwargs == {}
    assert report["trial_poll_timeout_s"] == 0.2 and "slow_link" not in report
    assert [call[1] for call in fake.calls if call[0] == "did_FD00"] == [10.0, 0.2, 10.0]


def test_the_slow_links_send_bound_is_longer_than_any_send_of_a_stack_that_runs():
    # The largest request, max_frame_size bytes: a first frame (6 bytes of data) and consecutive
    # frames (7 each), a flow control before every 16 of them (the node's block size, app/diag.h),
    # each awaited at most N_Bs before can-isotp fails the send.
    size = diag.ISOTP_PARAMS["max_frame_size"]
    consecutive = -(-(size - 6) // 7)
    flow_controls = -(-consecutive // 16)
    assert (consecutive, flow_controls) == (585, flasher.SLOW_LINK_FLOW_CONTROLS)
    n_bs_s = diag.ISOTP_PARAMS["rx_flowcontrol_timeout"] / 1000
    assert flasher.SLOW_LINK_SEND_TIMEOUT_S > flow_controls * n_bs_s
    # Still well within the bound the system tests give the flasher's whole run.
    assert flasher.TRIAL_WAIT_S + flasher.SLOW_LINK_SEND_TIMEOUT_S < 240.0


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("slow_link", [False, True], ids=["host-default", "slow-link"])
def test_a_stack_ended_by_an_error_of_the_bus_fails_wait_for_trial_in_bounded_time(
        udp_spec, monkeypatch, slow_link):
    # The tester's bus refuses its first frame (as UdpBus does when the kernel refuses a
    # datagram, socketcan on ENOBUFS): the exception ends can-isotp's thread, after it completed
    # the single frame's send. The poll's request then goes unanswered; the next one is queued
    # to the ended thread. Without a bound, --slow-link's blocking send would wait for it
    # forever and the flasher would write no report; with SLOW_LINK_SEND_TIMEOUT_S (shortened)
    # it fails the step. Without --slow-link each poll times out until wait_s.
    monkeypatch.setattr(flasher, "SLOW_LINK_SEND_TIMEOUT_S", 0.5)
    report = flasher.Report(can=udp_spec, image={})
    outcome: dict = {}
    with _connect(udp_spec, slow_link) as client:
        stack = client.conn.subconn.isotp_layer
        send = stack.bus.send
        sends = []

        def refuse_first(message, timeout=None):
            sends.append(message)
            if len(sends) == 1:
                raise can.CanOperationError("Failed to transmit: refused (the test's)")
            return send(message, timeout)

        stack.bus.send = refuse_first

        def wait_for_trial():
            try:
                flasher.run_step(report, "wait_for_trial", lambda: flasher._wait_for_trial(
                    client, "B", 1.0, flasher.SLOW_LINK_TRIAL_POLL_TIMEOUT_S))
            except flasher.StepFailed as failed:
                outcome["cause"] = failed.__cause__

        worker = threading.Thread(target=wait_for_trial, daemon=True)
        worker.start()
        worker.join(10.0)
        assert not worker.is_alive(), "wait_for_trial still waits on the ended stack"
        assert len(sends) == 1 and not stack.main_thread.is_alive()
    record = report.steps[-1]
    assert (record["name"], record["ok"]) == ("wait_for_trial", False)
    if slow_link:
        assert isinstance(outcome["cause"], isotp.errors.BlockingSendTimeout)
        assert record["error"] == "BlockingSendTimeout: Failed to send IsoTP frame in time"
    else:
        assert isinstance(outcome["cause"], flasher.StepFailed)
        assert record["error"].startswith("no trial in slot B within 1.0 s")


class RunningNode(SlowLinkNode):
    """The node before a download, on a UDP bus, taking frames as they come: 22 FD 00 says that
    `running` runs (confirmed, 1.0.0), each session request is granted, and every other request,
    the erase among them, is refused with 7F <SID> 22 after it was recorded, so a sequence ends
    at the erase. Enough for the steps up to the erase, between which the linked-slot check
    stands."""

    def __init__(self, spec: str, running: str = "A") -> None:
        super().__init__(spec, per_frame_s=0.0)
        self.running = running

    def answer(self, request: bytes) -> bytes | None:
        if request == bytes([0x22, 0xFD, 0x00]):
            return bytes([0x62, 0xFD, 0x00]) + boot_info_bytes("AB".index(self.running), 1, 0, 0,
                                                               0x01000000)
        if request[0] == 0x10:
            return bytes([0x50, request[1], 0x00, 0x32, 0x01, 0xF4])
        return bytes([0x7F, request[0], 0x22])

    def erase_requests(self) -> list[bytes]:
        start = bytes([0x31, 0x01]) + diag.RID_ERASE_MEMORY.to_bytes(2, "big")
        return [request for request in self.requests if request.startswith(start)]


#: The host's steps up to the erase, without the linked-slot check.
STEPS_TO_ERASE = ["boot_info", "default_session", "extended_session", "programming_session",
                  "erase"]
BOOT_INFO_REQUEST = bytes([0x22, 0xFD, 0x00])


@pytest.fixture
def m3_images(tmp_path) -> dict[str, Path]:
    """An mps2-an385 image (1.1.0) linked for each slot: the cm3 build's node when it was built
    (fcn_node_cm3_a.bin and _b.bin), else test_image.m3_payload()'s with 512 bytes of code.
    Slot B's payload ends in 256 more bytes of 0xFF, as erased flash reads: no word of its
    vector table changes, so it is linked for the same slot, and an erase's size tells the two
    images apart also when they are the built nodes, which can have the same size."""
    built = {slot: paths.cm3_node(slot.lower()) for slot in "AB"}
    images = {}
    for slot in "AB":
        payload = (built[slot].read_bytes() if all(path.is_file() for path in built.values())
                   else m3_payload(slot, code=512)) + bytes([0xFF]) * 256 * "AB".index(slot)
        assert image_format.linked_slot(payload) == slot
        images[slot] = tmp_path / f"linked-{slot.lower()}.img"
        images[slot].write_bytes(image_format.pack(payload, image_format.parse_version("1.1.0"),
                                                   image_format.TARGETS["mps2-an385"]))
    return images


def _names(report: dict) -> list[str]:
    return [step["name"] for step in report["steps"]]


def test_a_swapped_pair_is_refused_at_linked_slot_before_anything_is_erased(udp_spec, m3_images,
                                                                           tmp_path):
    # Slot A runs, so slot B is the target, and the image given for slot B is linked for slot A.
    # Through tester.run_flasher() without an IMAGE, as a target test runs it.
    path = tmp_path / "report.json"
    with RunningNode(udp_spec, running="A") as node:
        status, report, err = tester.run_flasher(udp_spec, None, path, "--slot-a",
                                                 str(m3_images["B"]), "--slot-b",
                                                 str(m3_images["A"]))
    assert status == 2, err
    assert (report["result"], report["failed_step"]) == ("failed", "linked_slot")
    assert _names(report) == ["boot_info", "linked_slot"]
    record = report["steps"][-1]
    assert (record["ok"], record["error"]) == (False, "image linked for slot A, target slot B")
    assert (report["slot"], report["linked_slot"]) == ("B", "A")
    assert report["image"]["path"] == str(m3_images["A"])
    assert report["slot_images"] == {"A": str(m3_images["B"]), "B": str(m3_images["A"])}
    assert node.requests == [BOOT_INFO_REQUEST]       # nothing after it, no erase request
    assert "FAILED image linked for slot A, target slot B" in err


@pytest.mark.parametrize("running", ["A", "B"])
def test_a_correct_pair_passes_linked_slot_and_the_target_slots_image_goes_on_to_the_erase(
        udp_spec, m3_images, tmp_path, running):
    target = "B" if running == "A" else "A"
    path = tmp_path / "report.json"
    with RunningNode(udp_spec, running=running) as node:
        status = flasher.main(["--can", udp_spec, "--report", str(path), "--no-reset",
                               "--slot-a", str(m3_images["A"]), "--slot-b", str(m3_images["B"])])
    report = json.loads(path.read_text())
    # The fake node refuses the erase: the sequence went past linked_slot to it.
    assert (status, report["failed_step"]) == (2, "erase")
    assert _names(report) == ["boot_info", "linked_slot", *STEPS_TO_ERASE[1:]]
    assert all(step["ok"] for step in report["steps"][:-1])
    assert (report["slot"], report["linked_slot"]) == (target, target)
    assert report["image"]["path"] == str(m3_images[target])
    size = m3_images[target].stat().st_size
    assert node.erase_requests() == [
        bytes([0x31, 0x01, 0xFF, 0x00, 0x44]) + flasher.SLOT_ADDRESSES[target].to_bytes(4, "big")
        + size.to_bytes(4, "big")]


def test_a_random_mps2_payload_reaches_the_erase_without_the_option_and_stops_at_linked_slot(
        udp_spec, tmp_path, capsys):
    # The system tests' "data-mps2" (fcn_tools.bench.make_images): random bytes packed for
    # mps2-an385, which tests/system/test_download_faults.py downloads with the flasher's
    # defaults and the node refuses at the check. Without the option the flasher must still
    # send it (here up to the erase request); with --check-linked-slot it stops before.
    payload = random.Random(DATA_SEED).randbytes(tester.DATA_PAYLOAD_SIZE)
    data_mps2 = tmp_path / "data-mps2.img"
    data_mps2.write_bytes(image_format.pack(payload, image_format.parse_version("1.5.0"),
                                            image_format.TARGETS["mps2-an385"]))
    path = tmp_path / "report.json"
    argv = ["--can", udp_spec, "--report", str(path), "--no-reset"]
    with RunningNode(udp_spec, running="A") as node:
        assert flasher.main([*argv, str(data_mps2)]) == 2
        report = json.loads(path.read_text())
        assert (_names(report), report["failed_step"]) == (STEPS_TO_ERASE, "erase")
        assert "linked_slot" not in report and "slot_images" not in report
        assert len(node.erase_requests()) == 1
        node.requests.clear()
        assert flasher.main([*argv, "--check-linked-slot", str(data_mps2)]) == 2
        report = json.loads(path.read_text())
        assert (_names(report), report["failed_step"]) == (["boot_info", "linked_slot"],
                                                           "linked_slot")
        assert report["steps"][-1]["error"] == ("image linked for slot none, target slot B "
                                                "(lib/bootimg's check in slot B: stack)")
        assert report["linked_slot"] is None
        assert node.requests == [BOOT_INFO_REQUEST]
    assert "FAILED image linked for slot none, target slot B" in capsys.readouterr().err


def test_with_the_option_the_hosts_steps_have_linked_slot_after_boot_info(fake, m3_images):
    report = flasher.flash("udp:1", m3_images["B"], check_linked_slot=True).as_json()
    assert report["result"] == "confirmed"
    assert _names(report) == [
        "boot_info", "linked_slot", "default_session", "extended_session", "programming_session",
        "erase", "request_download", "transfer", "transfer_exit", "check", "ecu_reset",
        "wait_for_trial", "read_version", "extended_session_trial", "confirm",
        "boot_info_confirmed"]
    assert report["linked_slot"] == "B" and "slot_images" not in report
    # --address names the target: an address that is no slot's start has no slot to check.
    fake.calls.clear()
    report = flasher.flash("udp:1", m3_images["B"], address=0x5000,
                           check_linked_slot=True).as_json()
    assert (report["failed_step"], report["slot"]) == ("linked_slot", "?")
    assert report["steps"][-1]["error"].startswith("the address is no slot's start")
    assert [call[0] for call in fake.calls] == ["did_FD00"]
    # A pair on a node without a hand-off: no target slot, so no image was chosen.
    fake.answers["did_FD00"] = lambda: SimpleNamespace(service_data=SimpleNamespace(
        values={diag.DID_BOOT_INFO: boot_info_bytes(0, 0, 0, 0, 0, handoff=False)}))
    report = flasher.flash("udp:1", None, slot_images=m3_images).as_json()
    assert report["failed_step"] == "target_slot" and report["image"] is None
    assert report["slot_images"] == {slot: str(m3_images[slot]) for slot in "AB"}


@pytest.mark.parametrize("case, message", [
    ("image-and-pair", "IMAGE and --slot-a/--slot-b exclude each other"),
    ("slot-a-alone", "--slot-a and --slot-b go together"),
    ("slot-b-alone", "--slot-a and --slot-b go together"),
    ("pair-and-address", "--address and --slot-a/--slot-b exclude each other"),
    ("no-image", "give IMAGE, or --slot-a IMAGE and --slot-b IMAGE"),
])
def test_slot_images_that_do_not_go_together_are_status_1_before_any_request(
        fake, m3_images, capsys, case, message):
    a, b = str(m3_images["A"]), str(m3_images["B"])
    arguments = {"image-and-pair": ["--slot-a", a, "--slot-b", b, a],
                 "slot-a-alone": ["--slot-a", a], "slot-b-alone": ["--slot-b", b],
                 "pair-and-address": ["--slot-a", a, "--slot-b", b, "--address", "0x2000"],
                 "no-image": ["--check-linked-slot"]}[case]
    with pytest.raises(SystemExit) as stopped:
        flasher.main(["--can", "udp:1", *arguments])
    assert stopped.value.code == 1
    assert fake.calls == [] and not hasattr(fake, "spec")
    assert f"python -m fcn_tools.flasher: error: {message}" in capsys.readouterr().err


@pytest.mark.parametrize("options", [["--slot-a", "{host}", "--slot-b", "{m3}"],
                                     ["--slot-a", "{m3}", "--slot-b", "{host}"],
                                     ["--check-linked-slot", "{host}"]],
                         ids=["host-for-a", "host-for-b", "host-checked"])
def test_a_host_image_is_never_checked_for_a_slot_and_is_status_1(fake, m3_images, image_file,
                                                                  tmp_path, capsys, options):
    # A host image runs from either slot: the check is for mps2-an385 images only, so asking it
    # of a host image is an argument the flasher refuses, before the bus is opened.
    report = tmp_path / "report.json"
    argv = [option.format(host=image_file, m3=m3_images["B"]) for option in options]
    assert flasher.main(["--can", "udp:1", "--report", str(report), *argv]) == 1
    assert fake.calls == [] and not hasattr(fake, "spec") and not report.exists()
    assert (f"fcn_tools.flasher: {image_file}: an image for target host, not mps2-an385"
            in capsys.readouterr().err)


@pytest.mark.parametrize("case, message", [
    ("image-and-pair", "give an image, or the images for slot A and slot B"),
    ("neither", "give an image, or the images for slot A and slot B"),
    ("slot-a-alone", r"the images for slots \['A', 'B'\], not \['A'\]"),
    ("pair-and-address", "--address and --slot-a/--slot-b exclude each other"),
])
def test_flash_refuses_slot_images_that_do_not_go_together_before_the_bus_is_opened(
        fake, m3_images, case, message):
    # main() refuses the command-line forms first (above); flash() refuses them for a caller of
    # the function.
    image_path, options = {
        "image-and-pair": (m3_images["A"], {"slot_images": m3_images}),
        "neither": (None, {}),
        "slot-a-alone": (None, {"slot_images": {"A": m3_images["A"]}}),
        "pair-and-address": (None, {"slot_images": m3_images, "address": 0x2000}),
    }[case]
    with pytest.raises(ValueError, match=message):
        flasher.flash("udp:1", image_path, **options)
    assert fake.calls == [] and not hasattr(fake, "spec")


def test_a_file_shorter_than_its_header_says_is_checked_at_the_headers_size(tmp_path):
    # lib/bootimg takes the payload's size from the header. Word 47 points at the payload's
    # last byte, and the file ends 16 bytes before it, the payload's trailing 0xFF bytes cut
    # off: the node's check accepts the file (the bytes missing read 0xFF in erased flash), and
    # the bootloader would find the vector in the code. Checked at the file's length, the
    # vector would lie outside the payload, and the image would be linked for no slot.
    first = (image_format.MPS2_CPU_BASE + image_format.SLOT_ADDRESSES["B"]
             + image_format.HEADER_SIZE + image_format.TABLE_SIZE)
    table = m3_payload("B")[:image_format.TABLE_SIZE]
    code = bytes(range(256)) + bytes(240) + bytes([0xFF]) * 16
    last = (first + len(code) - 1) | 1
    payload = table[:47 * 4] + last.to_bytes(4, "little") + code
    data = image_format.pack(payload, image_format.parse_version("1.1.0"),
                             image_format.TARGETS["mps2-an385"])[:-16]
    assert image_format.verify(data, target=image_format.TARGETS["mps2-an385"]).status \
        == image_format.Status.OK
    assert image_format.linked_slot(data[image_format.HEADER_SIZE:]) is None
    report = flasher.Report(can="udp:1", image=None)
    flasher._check_linked_slot(report, data, "B")    # noqa: SLF001 (the step's own function)
    assert report.extra["linked_slot"] == "B"


def test_a_file_cut_inside_its_vector_table_is_linked_for_no_slot_and_nothing_is_erased(
        fake, tmp_path):
    # The file ends after the table's first four words (the stack and the three handlers, all
    # valid for slot B). In erased flash the vectors missing read 0xFFFFFFFF, which is no
    # handler; read as zeros they would be unused vectors, and the cut image linked for slot B.
    whole = image_format.pack(m3_payload("B", code=512), image_format.parse_version("1.1.0"),
                              image_format.TARGETS["mps2-an385"])
    cut = whole[:image_format.HEADER_SIZE + 16]
    assert image_format.linked_slot(
        cut[image_format.HEADER_SIZE:].ljust(len(whole) - image_format.HEADER_SIZE, b"\x00")) == "B"
    path = tmp_path / "cut.img"
    path.write_bytes(cut)
    report = flasher.flash("udp:1", path, check_linked_slot=True).as_json()
    assert (report["failed_step"], report["linked_slot"]) == ("linked_slot", None)
    assert report["steps"][-1]["error"] == ("image linked for slot none, target slot B "
                                            "(lib/bootimg's check in slot B: vector)")
    assert [call[0] for call in fake.calls] == ["did_FD00"]


#: The address space of the process in the next test: far below the 4 GiB of a payload padded
#: to a size of 0xFFFFFFFF, far above what Python and the flasher's imports take.
CHECK_ADDRESS_SPACE = 1 << 30


def test_a_header_size_no_slot_holds_is_checked_at_a_slots_size_without_allocating_it(
        tmp_path):
    # The header says 0xFFFFFFFF bytes and the file holds a payload with a valid table for
    # slot B. The node's check refuses the size; the step must still give a verdict, padding
    # the payload to a slot's size at most. Padded to the header's size it would need 4 GiB:
    # in a process limited to CHECK_ADDRESS_SPACE that is a MemoryError, not a long wait or a
    # host out of memory.
    payload = m3_payload("B")
    header = replace(image_format.make_header(payload, image_format.parse_version("1.1.0"),
                                              image_format.TARGETS["mps2-an385"]),
                     payload_size=0xFFFFFFFF)
    path = tmp_path / "huge.img"
    path.write_bytes(image_format.encode_header(header) + payload)
    assert image_format.verify(path.read_bytes(),
                               target=image_format.TARGETS["mps2-an385"]).status \
        == image_format.Status.BAD_PAYLOAD_SIZE
    script = ("import resource, sys\n"
              "from pathlib import Path\n"
              "from fcn_tools import flasher\n"
              f"resource.setrlimit(resource.RLIMIT_AS, ({CHECK_ADDRESS_SPACE}, "
              f"{CHECK_ADDRESS_SPACE}))\n"
              "report = flasher.Report(can='none', image=None)\n"
              "flasher._check_linked_slot(report, Path(sys.argv[1]).read_bytes(), 'B')\n"
              "print(report.extra['linked_slot'])\n")
    done = subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True,
                          text=True, timeout=60, check=False)
    assert (done.returncode, done.stdout) == (0, "B\n"), done.stderr


def test_the_report_of_a_single_image_names_it_when_the_sequence_ends_at_boot_info(
        fake, image_file):
    # The image is read before the first request, and the report says which one the sequence
    # was for even when boot_info, its first step, fails.
    fake.answers["did_FD00"] = _raising(_negative(udsoncan.services.ReadDataByIdentifier, 0x22))
    report = flasher.flash("udp:1", image_file).as_json()
    assert (report["failed_step"], _names(report)) == ("boot_info", ["boot_info"])
    assert report["image"]["path"] == str(image_file)
    assert report["image"]["size"] == image_file.stat().st_size


def test_a_trial_of_another_version_fails(fake, image_file):
    fake.version = 0x01040000
    report = flasher.flash("udp:1", image_file).as_json()
    assert report["failed_step"] == "version_check"


def test_a_node_without_a_hand_off_needs_an_address(fake, image_file):
    fake.answers["did_FD00"] = lambda: SimpleNamespace(service_data=SimpleNamespace(
        values={diag.DID_BOOT_INFO: boot_info_bytes(0, 0, 0, 0, 0, handoff=False)}))
    report = flasher.flash("udp:1", image_file).as_json()
    assert report["failed_step"] == "target_slot"
    report = flasher.flash("udp:1", image_file, address=0x102000, reset=False).as_json()
    assert report["result"] == "committed" and report["slot"] == "B"


def test_the_command_line_writes_the_report_and_says_how_it_went(fake, image_file, tmp_path,
                                                                capsys):
    path = tmp_path / "report.json"
    assert flasher.main(["--can", "udp:1", "--report", str(path), str(image_file)]) == 0
    assert json.loads(path.read_text())["result"] == "confirmed"
    assert "result: confirmed" in capsys.readouterr().err

    def refuse():
        raise _negative(udsoncan.services.DiagnosticSessionControl, 0x7E)
    fake.answers["session_3"] = refuse
    assert flasher.main(["--can", "udp:1", str(image_file)]) == 2
    assert json.loads(capsys.readouterr().out)["failed_step"] == "extended_session"

    not_an_image = tmp_path / "junk.img"
    not_an_image.write_bytes(bytes(1000))
    assert flasher.main(["--can", "udp:1", str(not_an_image)]) == 1
    assert flasher.main(["--can", "udp:1", str(tmp_path / "missing.img")]) == 1


def _raising(error: BaseException):
    def action():
        raise error
    return action


#: Each request of the sequence (the FakeClient's name of its answer) and the step it is in.
REQUESTS_AND_STEPS = [("did_FD00", "boot_info"), ("session_1", "default_session"),
                      ("session_3", "extended_session"), ("session_2", "programming_session"),
                      ("routine_FF00", "erase"), ("download", "request_download"),
                      ("transfer_2", "transfer"), ("exit", "transfer_exit"),
                      ("routine_FF01", "check"), ("reset_1", "ecu_reset"),
                      ("did_FD00 after the reset", "wait_for_trial"),
                      ("did_F189", "read_version"), ("routine_F000", "confirm")]


def _answer_with(fake: FakeClient, request: str, error: BaseException) -> None:
    if request == "did_FD00 after the reset":
        before_the_reset = fake.read_data_by_identifier

        def read(did):
            if did == diag.DID_BOOT_INFO and fake.reset_done:
                raise error
            return before_the_reset(did)
        fake.read_data_by_identifier = read
    else:
        fake.answers[request] = _raising(error)


def _failed_run(image_file: Path, tmp_path: Path, capsys) -> tuple[dict, str]:
    """main() with a report file: status 2; the report and what went to stderr."""
    path = tmp_path / "report.json"
    assert flasher.main(["--can", "udp:1", "--report", str(path), str(image_file)]) == 2
    return json.loads(path.read_text()), capsys.readouterr().err


@pytest.mark.parametrize("request_name, step", REQUESTS_AND_STEPS,
                         ids=[step for _, step in REQUESTS_AND_STEPS])
def test_an_unexpected_answer_fails_its_step_with_the_report(fake, image_file, tmp_path, capsys,
                                                             request_name, step):
    # A valid answer that is not the one to the request, as udsoncan reports it with
    # exception_on_unexpected_response (fcn_tools.diag); at every request the exception that
    # client.transfer_data() raises for 76 with the counter of another block.
    error = UnexpectedResponseException(
        udsoncan.Response.from_payload(bytes([0x76, 0x03])),
        "Block sequence number of response (0x03) does not match request block sequence "
        "number (0x02)")
    _answer_with(fake, request_name, error)
    report, err = _failed_run(image_file, tmp_path, capsys)
    assert report["result"] == "failed" and report["failed_step"] == step
    record = report["steps"][-1]
    assert (record["name"], record["ok"]) == (step, False)
    assert record["error"] == f"unexpected response: {error}"
    assert "does not match request block sequence number (0x02)" in record["error"]
    assert all(earlier["ok"] for earlier in report["steps"][:-1])
    assert f"FAILED unexpected response: {error}" in err and "result: failed" in err


def _too_short_routine_answer() -> None:
    # 71 01 FF: a RoutineControl answer without the second byte of its RID, decoded as udsoncan
    # decodes it (exception_on_invalid_response raises what this raises).
    udsoncan.services.RoutineControl.interpret_response(
        udsoncan.Response.from_payload(bytes([0x71, 0x01, 0xFF])))


@pytest.mark.parametrize("request_name, step, error, text", [
    ("routine_FF01", "check", None, "invalid response: RoutineControl service execution "
                                    "returned an invalid response"),
    ("exit", "transfer_exit", OSError(errno.ENETDOWN, "Network is down"),
     f"OSError: [Errno {errno.ENETDOWN}] Network is down"),
    # As python-can's SocketCAN bus raises it for a send(2) that fails.
    ("transfer_2", "transfer", can.CanOperationError("Failed to transmit: No buffer space "
                                                     "available", errno.ENOBUFS),
     f"CanOperationError: Failed to transmit: No buffer space available [Error Code "
     f"{errno.ENOBUFS}]"),
    # As can-isotp's blocking send (--slow-link) raises it, for a flow control that never came
    # among other reasons.
    ("transfer_2", "transfer", isotp.errors.BlockingSendFailure("Error while sending IsoTP "
                                                                "frame"),
     "BlockingSendFailure: Error while sending IsoTP frame"),
], ids=["invalid-answer", "oserror", "can-error", "isotp-send-failure"])
def test_an_invalid_answer_or_an_error_of_the_bus_fails_its_step_with_the_report(
        fake, image_file, tmp_path, capsys, request_name, step, error, text):
    if error is None:
        with pytest.raises(InvalidResponseException):        # what udsoncan raises for it
            _too_short_routine_answer()
        fake.answers[request_name] = _too_short_routine_answer
    else:
        _answer_with(fake, request_name, error)
    report, err = _failed_run(image_file, tmp_path, capsys)
    assert report["result"] == "failed" and report["failed_step"] == step
    record = report["steps"][-1]
    assert (record["name"], record["ok"]) == (step, False)
    assert record["error"].startswith(text), record["error"]
    assert f"FAILED {text}" in err


def test_a_block_length_that_leaves_no_data_fails_request_download(fake, image_file, tmp_path,
                                                                   capsys):
    fake.answers["download"] = lambda: SimpleNamespace(service_data=SimpleNamespace(max_length=2))
    report, _ = _failed_run(image_file, tmp_path, capsys)
    assert report["failed_step"] == "request_download"
    assert report["steps"][-1]["error"] == "maxNumberOfBlockLength 2 leaves no data"
    assert not [call for call in fake.calls if call[0].startswith("transfer")]


def test_an_error_of_the_flasher_between_two_steps_ends_it_with_the_report(
        fake, image_file, tmp_path, capsys, monkeypatch):
    def defect(response):
        raise RuntimeError("a defect after the erase")
    monkeypatch.setattr(flasher, "_routine_record", defect)
    report, err = _failed_run(image_file, tmp_path, capsys)
    assert report["result"] == "failed" and report["failed_step"] is None
    assert report["error"] == "RuntimeError: a defect after the erase"
    assert [step["name"] for step in report["steps"]][-1] == "erase"
    assert all(step["ok"] for step in report["steps"])
    assert "error: RuntimeError: a defect after the erase" in err


def test_an_error_closing_the_bus_after_the_sequence_ends_it_with_the_report(
        monkeypatch, image_file, tmp_path, capsys):
    client = FakeClient()

    @contextlib.contextmanager
    def connect(spec, **kwargs):
        yield client
        # After the last request, as shutting the bus down could fail.
        raise OSError(errno.EBADF, "Bad file descriptor")
    monkeypatch.setattr(diag, "connect", connect)
    monkeypatch.setattr(flasher, "TRIAL_POLL_S", 0.0)
    report, err = _failed_run(image_file, tmp_path, capsys)
    text = f"closing the bus: OSError: [Errno {errno.EBADF}] Bad file descriptor"
    assert report["result"] == "failed" and report["failed_step"] is None
    assert report["error"] == text
    assert [step["name"] for step in report["steps"]][-1] == "boot_info_confirmed"
    assert all(step["ok"] for step in report["steps"])
    assert report["confirmed_by"] == "routine"
    assert f"error: {text}" in err


def test_an_interrupt_goes_through_and_its_step_still_has_a_complete_record(fake, image_file):
    report = flasher.Report(can="udp:1", image={})
    with pytest.raises(KeyboardInterrupt):
        flasher.run_step(report, "transfer", _raising(KeyboardInterrupt()))
    assert (report.steps[-1]["name"], report.steps[-1]["ok"]) == ("transfer", False)
    assert "duration_s" in report.steps[-1]
    fake.answers["transfer_2"] = _raising(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        flasher.main(["--can", "udp:1", str(image_file)])


@pytest.mark.parametrize("arguments", [
    [], ["--address", "zz"], ["--address", "0x100000000"], ["--address", "-1"], ["--bogus"],
    ["--trial-wait-s", "soon"], ["--trial-wait-s", "-1"], ["--trial-wait-s", "0"],
    ["--trial-wait-s", "nan"], ["--trial-wait-s", "inf"], ["--trial-wait-s", "1e400"],
], ids=["no-arguments", "address-not-a-number", "address-too-big", "address-negative",
        "unknown-option", "wait-not-a-number", "wait-negative", "wait-zero", "wait-nan",
        "wait-infinite", "wait-overflows-to-infinite"])
def test_an_argument_the_flasher_refuses_is_status_1_before_any_request(fake, image_file,
                                                                        capsys, arguments):
    argv = ["--can", "udp:1", *arguments, str(image_file)] if arguments else []
    with pytest.raises(SystemExit) as stopped:
        flasher.main(argv)
    assert stopped.value.code == 1
    assert fake.calls == []
    assert "python -m fcn_tools.flasher: error: " in capsys.readouterr().err


def test_the_highest_address_of_32_bits_goes_to_the_node_which_judges_it(fake, image_file,
                                                                         tmp_path):
    # --address takes any address of 32 bits, a slot's or not: the node refuses one that is no
    # slot's (requestOutOfRange, lib/uds/uds.h), a failed erase and not a usage error.
    fake.answers["routine_FF00"] = _raising(_negative(udsoncan.services.RoutineControl, 0x31))
    path = tmp_path / "report.json"
    assert flasher.main(["--can", "udp:1", "--report", str(path), "--address", "0xFFFFFFFF",
                         str(image_file)]) == 2
    report = json.loads(path.read_text())
    assert (report["slot"], report["address"]) == ("?", 0xFFFFFFFF)
    assert (report["failed_step"], report["steps"][-1]["nrc"]) == ("erase", 0x31)
    assert ("routine_data", bytes([0x44]) + bytes([0xFF]) * 4
            + image_file.stat().st_size.to_bytes(4, "big")) in fake.calls


def test_a_trial_wait_must_outlast_the_first_requests_delay(monkeypatch, image_file, capsys):
    # Without the fake's TRIAL_POLL_S of 0: the first request for the trial goes TRIAL_POLL_S
    # after the reset's answer, so a wait of that or less sends none and is refused; a wait
    # just longer reaches flash() as given.
    waits = []
    monkeypatch.setattr(flasher, "flash", lambda spec, image, **kwargs: waits.append(
        kwargs["trial_wait_s"]) or flasher.Report(can=spec, image=None, result="confirmed"))
    argv = ["--can", "udp:1", str(image_file), "--trial-wait-s"]
    with pytest.raises(SystemExit) as stopped:
        flasher.main([*argv, f"{flasher.TRIAL_POLL_S}"])
    assert stopped.value.code == 1 and waits == []
    assert "not a finite wait longer than 0.05 s" in capsys.readouterr().err
    assert flasher.main([*argv, f"{flasher.TRIAL_POLL_S + 0.001}"]) == 0
    assert waits == [pytest.approx(flasher.TRIAL_POLL_S + 0.001)]


def test_a_report_file_that_cannot_be_written_is_status_1_before_any_request(fake, image_file,
                                                                             tmp_path):
    report = tmp_path / "no such directory" / "report.json"
    assert flasher.main(["--can", "udp:1", "--report", str(report), str(image_file)]) == 1
    assert fake.calls == []


def test_a_bus_that_cannot_be_opened_is_status_1(monkeypatch, image_file, tmp_path, capsys):
    @contextlib.contextmanager
    def cannot_open(spec, **kwargs):
        # As fcn_tools.udpbus raises it when its socket cannot bind.
        raise can.CanInitializationError("cannot bind 127.0.0.1:1 for the UDP bus: "
                                         "Permission denied", errno.EACCES)
        yield  # a generator, as contextmanager needs
    monkeypatch.setattr(diag, "connect", cannot_open)
    report = tmp_path / "report.json"
    assert flasher.main(["--can", "udp:1", "--report", str(report), str(image_file)]) == 1
    assert "cannot bind 127.0.0.1:1" in capsys.readouterr().err
    assert not report.exists()               # opened first, and removed again


def test_an_image_that_cannot_be_read_leaves_no_report_file(fake, tmp_path):
    report = tmp_path / "report.json"
    report.write_text("a report of an earlier run\n")
    assert flasher.main(["--can", "udp:1", "--report", str(report),
                         str(tmp_path / "missing.img")]) == 1
    assert not report.exists() and fake.calls == []


def test_a_file_that_ends_after_its_header_is_no_image_and_sends_no_request(fake, image_file,
                                                                            tmp_path, capsys):
    # A valid header and no payload, as a copy cut short can leave it: downloading it would erase
    # the target slot for nothing.
    path = tmp_path / "header-only.img"
    path.write_bytes(image_file.read_bytes()[:image_format.HEADER_SIZE])
    report = tmp_path / "report.json"
    assert flasher.main(["--can", "udp:1", "--report", str(report), str(path)]) == 1
    assert fake.calls == [] and not hasattr(fake, "spec") and not report.exists()
    assert (f"fcn_tools.flasher: {path}: {image_format.HEADER_SIZE} bytes, not an image"
            in capsys.readouterr().err)
