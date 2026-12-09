# SPDX-License-Identifier: MIT
"""The update of the Cortex-M3 node over the bus: a UDS download through the flasher the host's
tests use (python -m fcn_tools.flasher), the reset into the trial, the confirm, and the trial's
image running from slot B, all over a UDP CAN bus that the node is on through its UART1 and the
bridge (TargetBoard.bridged(), conftest.py; fcn_tools.canbridge).

Node A 1.0.0 runs in slot A from lib/boot's factory state. Before the update the test is a
tester on the bus: a ping answered with its pong, 22 F1 89 naming 1.0.0 and 22 FD 00 naming slot
A confirmed. Then the flasher runs with --slow-link (the link's bytes cross a UART: P2client from
the end of each request's send, a longer wait for the trial's answers) and --slot-a/--slot-b
(node 2.0.0 linked for each slot: the flasher picks the one for the slot that does not run, B,
and checks its vector table in its step linked_slot before it erases anything). The node takes
the download in node A's can_rx, diag and flash tasks, checks and commits it, resets at the
ECUReset, its bootloader starts node B as the trial, the flasher finds the trial and confirms
it. The test asserts the outcome: the flasher's report, the node's console, the counts of both
starts (node A's in its reset report, node B's copied out of the stopped guest), the bridge's
counters, the stream the node wrote on UART1, the flash read both ways after the power-off, and
the next power-on, without a bridge, starting node B confirmed. Whether the tester's confirm
routine or the trial's own 5 s window confirmed it depends on the host's speed (the window
runs in guest time, without -icount): the flasher accepts both, and so does the test.

The negative case: an image that does not validate, downloaded whole over the same bus. It is
the test payload "good" linked for slot B, 2.0.0, with one bit of its last payload byte flipped
after packing: its header's SHA-256 no longer matches, while its vector table, which the
flasher's linked_slot step reads, is intact (the test checks both with fcn_tools.image), so
only the node's digest check can refuse it. The flasher runs as an operator would with one
image, positional and without --check-linked-slot: boot_info finds slot B the target. Node A
erases slot B, takes the transfer and refuses the image at the check routine with 7F 31 72
(generalProgrammingFailure, as test_download_faults.py on the host); the flasher stops there,
with no ECUReset. The node stays on A: watched for 5 of its seconds after the refusal, it still
answers on the bus (a pong, 22 F1 89 naming 1.0.0, 22 FD 00 naming slot A confirmed) with the
one start the console and the bridge saw, the flash read both ways after the power-off has
slot A confirmed and slot B WRITING (never started), and the next power-on, without a bridge,
starts slot A confirmed.

The node transmits through lib/can's controller model (platform/cm3/cm3_can.c), which paces
its frames at 500 kbit/s, acknowledges them and delivers the frames of the bus to the driver
(cm3_can.h, THE LINK'S RECEIVE SIDE): the conditions of the trial's confirm on the bus (error
active, no bus off, acknowledged frames, app/update.h) are the model's verdict on a bus no other
node disturbs, and this test asserts none of them.

HARNESS FIGURES. The test prints the rate of the bytes the bridge wrote to the guest during the
transfer: the transfer's FRAME_IN packets (counted from its blocks, 20 bytes each on the wire)
over the transfer step's duration in the report, and the same for every FRAME_IN of the
flasher's run (the bridge's counters) over its whole run. Both are host time with QEMU
un-icounted and the link's bytes paced by the host and the guest's reads: a figure of the
harness on the host that runs it, never of the node, never asserted; they are also in the run's
inbound_rate.json.

QEMU runs without -icount: no time here is a figure, and a wait is for an outcome, with a timeout
far above what it needs. The run is repeated once for a stall of the host, or for a WATCHDOG
start before or after the ECUReset's REQUESTED one (TargetBoard.repeat_on_host_stall(),
conftest.py, TIMES); the negative case's run, which causes no start of its own, the same way.
The run's files (uart0.log, qemu.log, uart1.bin, canbridge.json, flash_report.json, and
inbound_rate.json for the update) stay in the test's work directory.
"""
from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

import can
import pytest

from fcn_tools import bus as bus_module
from fcn_tools import canbridge, canmirror, cm3node, diag, elf
from fcn_tools import image as image_format

pytestmark = [pytest.mark.target, pytest.mark.timeout(600)]

#: How long a wait for the node may take: far above what it needs; never a figure.
WAIT_S = 90.0
#: How long the tester waits for a pong: far above what it needs; never a figure.
ANSWER_S = 10.0
#: The node's line after cm3_can_start(), whose receiver is on from then (node_main_cm3.c).
STARTED = r"I main: scheduler starting"
#: The trial's line once it is confirmed (app.c): by the tester's routine, or by its own window.
CONFIRMED = (r"I app: (the trial in slot B is confirmed by the tester's confirm routine|"
             r"confirmed: slot B, image 2\.0\.0, is the active image)")
#: The node's line once a second (app.c, the health task).
ALIVE = r"I app: alive: {} s, "
_ALIVE_S = re.compile(r"I app: alive: (\d+) s, ")
#: How long node A is watched after it refused the image, in its alive lines' seconds (guest
#: time): an outcome to wait for, never a figure.
STAY_S = 5
#: The steps of the host's update (tests/system/test_download.py), with linked_slot after
#: boot_info: --slot-a/--slot-b add it (fcn_tools.flasher).
STEPS = ["boot_info", "linked_slot", "default_session", "extended_session", "programming_session",
         "erase", "request_download", "transfer", "transfer_exit", "check", "ecu_reset",
         "wait_for_trial", "read_version", "extended_session_trial", "confirm",
         "boot_info_confirmed"]
#: The steps of a positional IMAGE refused at the check: the host's up to the check, no
#: linked_slot (no --check-linked-slot) and nothing after it.
REFUSED_STEPS = ["boot_info", "default_session", "extended_session", "programming_session",
                 "erase", "request_download", "transfer", "transfer_exit", "check"]
#: The flash task's line when the check job finds the image invalid (app.c, log_job()).
CHECK_INVALID = r"W app: flash job check: invalid after"
#: The node's ISO-TP frames: a single frame carries 7 bytes, a first frame 6, a consecutive
#: frame 7 (classic CAN, lib/isotp).
SINGLE_FRAME_MAX, FIRST_FRAME_DATA, CONSECUTIVE_FRAME_DATA = 7, 6, 7

_BOOT_START = re.compile(r"I boot: fcn_boot \S+ starting: reset cause (\w+)")
_NODE_START = re.compile(r"I main: fcn_node \S+ starting")
_BUILD = re.compile(r"I main: build (\S+)$", re.MULTILINE)
#: The two lines of counts in a reset report (node_main_cm3.c, reset_report()).
_CAN_COUNTS = re.compile(r"^counts: can (\d+) done, (\d+) aborted, (\d+) refused, mirror (\d+) "
                         r"dropped\r?\ncounts: link (\d+) received, (\d+) bad; wire at reset "
                         r"(\d+) drained, (\d+) cut\r?$", re.MULTILINE)


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _frames_of_request(length: int) -> int:
    """The CAN frames of an ISO-TP request of `length` bytes."""
    if length <= SINGLE_FRAME_MAX:
        return 1
    return 1 + math.ceil((length - FIRST_FRAME_DATA) / CONSECUTIVE_FRAME_DATA)


def _transfer_frames(size: int, block_data: int) -> int:
    """The frames of the transfer's requests (36, its counter, then up to `block_data` bytes of
    an image of `size` bytes each)."""
    full, rest = divmod(size, block_data)
    frames = full * _frames_of_request(2 + block_data)
    return frames + (_frames_of_request(2 + rest) if rest else 0)


def _wait_until(condition) -> bool:
    """Whether `condition` came to hold within WAIT_S."""
    deadline = time.monotonic() + WAIT_S
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


@dataclass
class Update:
    """One bridged run of the update: the run, what the tester got from node A before it, the
    flasher's run, the bridge's counters around the flasher, and node B's counts at the end."""
    run: object
    pong: bytes
    version: str
    boot: diag.BootInfo
    flashed: object
    before: dict
    after: dict
    stats: dict[str, int]


def _update(board, ports, slot_a: Path, slot_b: Path, image_b: elf.ElfFile) -> Update:
    board.factory(board.image("node", "a", "1.0.0"))
    with board.bridged(ports) as run:
        started = run.board.wait_for(STARTED, WAIT_S)
        assert started.ended == "matched", f"node A did not start; see {run.path}"
        synced = _wait_until(lambda: run.bridge.counters()["syncs"] >= 1)
        assert synced, f"the bridge wrote no SYNC in {WAIT_S} s; see {run.path}"

        tester = bus_module.open_bus(run.can)
        try:
            tester.send(can.Message(arbitration_id=bus_module.ID_PING, data=b"\x01\x02\x03",
                                    is_extended_id=False))
            pong = bus_module.wait_for(tester, bus_module.is_pong, timeout=ANSWER_S)
        finally:
            tester.shutdown()
        assert pong is not None, f"no pong in {ANSWER_S} s; see {run.path}"
        with diag.connect(run.can) as client:
            version = diag.read_version(client)
            boot = diag.read_boot_info(client)

        before = run.bridge.counters()
        flashed = board.flasher(run, "--slow-link", "--slot-a", str(slot_a),
                                "--slot-b", str(slot_b))
        after = run.bridge.counters()
        # Here, not after the wait below: a failed update shows no confirm, and the report says
        # why.
        assert flashed.status == 0, (f"the flasher failed at {flashed.report.get('failed_step')}"
                                     f"; see {flashed.path}\n{flashed.stderr}")
        confirmed = run.board.wait_for(CONFIRMED, WAIT_S)
        assert confirmed.ended == "matched", \
            f"no confirm on the console ({confirmed.ended}); see {run.path}/uart0.log"
        run.board.stop()
        stats = cm3node.read_can_stats(run.board, image_b, run.path / "stats.bin")
    return Update(run, bytes(pong.data), version, boot, flashed, before, after, stats)


def test_an_update_over_the_bus_confirms_slot_b(board, ports, capsys):
    slot_a = board.image_file(board.image("node", "a", "2.0.0"))
    slot_b = board.image_file(board.image("node", "b", "2.0.0"))
    image_b = elf.read(board.build["node_b.elf"])
    # The ECUReset's REQUESTED start is the scenario's: a WATCHDOG start beside it is repeated.
    got = board.repeat_on_host_stall(lambda: _update(board, ports, slot_a, slot_b, image_b),
                                     expected_starts=("REQUESTED",))
    run, report, stats = got.run, got.flashed.report, got.stats
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    console = run.board.uart0()
    print(f"bridge {counters}; node B {stats}")

    # Node A before the update, over the bus.
    assert got.pong == b"\x01\x02\x03", got.pong.hex()
    assert got.version == "1.0.0", got.version
    assert (got.boot.slot, got.boot.mode, got.boot.image_version) == ("A", "confirmed", "1.0.0"), \
        got.boot

    # The flasher's report: the host's steps and linked_slot, all of them ok, the image for
    # slot B downloaded into slot B whole, the trial found and confirmed.
    assert got.flashed.status == 0, (got.flashed.stderr, got.flashed.path)
    assert report["result"] == "confirmed" and report["failed_step"] is None, report
    assert [step["name"] for step in report["steps"]] == STEPS, report["steps"]
    assert all(step["ok"] for step in report["steps"]), report["steps"]
    assert report["confirmed_by"] in ("routine", "node"), report.get("confirmed_by")
    assert (report["slot"], report["address"], report["linked_slot"]) == ("B", 0x102000, "B")
    assert report["slow_link"] is True
    assert report["image"]["path"] == str(slot_b) and report["image"]["version"] == "2.0.0"
    size = report["image"]["size"]
    assert size == slot_b.stat().st_size
    assert report["max_block_length"] == 1026 and report["block_data"] == 1024
    assert report["blocks"] == math.ceil(size / 1024) == len(report["blocks_s"])
    assert report["erase_status_record"] == [0, 0] and report["check_status_record"] == [0, 0]
    trial = report["boot_info_trial"]
    assert (trial["slot"], trial["mode"], trial["attempt"], trial["image_version"]) == \
        ("B", "trial", 1, "2.0.0"), trial
    assert report["version_read"] == "2.0.0"
    after = report["boot_info_after"]
    assert (after["slot"], after["confirm_state"]) == ("B", "CONFIRMED"), after

    # The node's console: node A took the download and committed it, reset at the request, and
    # the bootloader started node B (its build) as the trial, which was confirmed.
    path = run.path / "uart0.log"
    assert _BOOT_START.findall(console) == ["POWER_ON", "REQUESTED"], \
        f"see {path}\n{_tail(console)}"
    assert len(_NODE_START.findall(console)) == 2, f"see {path}"
    assert "download: slot at 0x102000 erased for" in console, f"see {path}"
    assert "the image validated and is committed as the trial" in console, f"see {path}"
    assert "ECUReset: resetting (requested by the tester)" in console, f"see {path}"
    assert "select: slot B as a trial, attempt 1 of 3, image 2.0.0" in console, f"see {path}"
    assert "I main: hand-off slot B trial attempt 1, image 2.0.0, event none" in console
    assert _BUILD.findall(console) == [cm3node.elf_build_id(board.build["node_a.elf"]),
                                       cm3node.elf_build_id(board.build["node_b.elf"])]
    assert "FATAL" not in console, f"see {path}\n{_tail(console)}"

    # Node A's counts in its reset report: the download's frames received, none bad, nothing
    # aborted, refused or dropped, nothing left in UART1's ring at the reset.
    reports = _CAN_COUNTS.findall(console)
    assert len(reports) == 1, f"{len(reports)} reset reports; see {path}"
    _, aborted, refused, dropped, received, bad, _, cut = (int(word) for word in reports[0])
    print(f"node A's reset report: {reports[0]}")
    transfer_frames = _transfer_frames(size, report["block_data"])
    assert (aborted, refused, dropped, bad, cut) == (0, 0, 0, 0, 0), reports[0]
    assert received >= transfer_frames, (reports[0], transfer_frames)
    # Node B's counts in the stopped guest: frames received and delivered by the controller
    # model, none lost on its wire or in the receive FIFO, nothing bad; its own frames all out.
    assert stats["link_synced"] == 1 and stats["rx_delivered"] > 0, stats
    assert stats["model_rx_frames"] > 0, stats
    assert (stats["rx_fifo_overruns"], stats["link_bad"]) == (0, 0), stats
    assert (stats["wire_overruns"], stats["rx_lost_fault"]) == (0, 0), stats
    assert (stats["mirror_dropped"], stats["tx_aborted"], stats["tx_refused"]) == (0, 0, 0), stats

    # The bridge: two starts of the node (A, then B), nothing bad, nothing lost on the way.
    assert counters["starts"] == 2 and counters["link_bad"] == 0, counters
    assert (counters["transport_overflow"], counters["bus_rx_overflow"]) == (0, 0), counters
    # Every frame of the flasher's run reached the guest queue's writer: the transfer's at
    # least.
    written = got.after["frames_to_guest"] - got.before["frames_to_guest"]
    assert written >= transfer_frames, (written, transfer_frames)

    # The node's stream on UART1: every frame in the DBC, two starts, and no bad block. The reset
    # report drained UART1's ring whole (cut 0 above), so the reset cut no packet; the bridge
    # decodes the same bytes the same way and counted none (link_bad 0 above): this read agrees.
    _, mirror, unknown = cm3node.decode_mirror(run.path / canbridge.UART1_FILE)
    assert unknown == 0, f"{unknown} frames not in the DBC; see {run.path}"
    onlines = [packet for packet in mirror.control if packet.type == canmirror.ONLINE]
    starts = [packet for n, packet in enumerate(onlines)
              if n == 0 or packet.value.nonce != onlines[n - 1].value.nonce]
    assert len(starts) == 2, [packet.value for packet in starts]
    assert mirror.bad == [], mirror.bad

    # The harness figures (module text): host time, never asserted.
    transfer_s = next(step["duration_s"] for step in report["steps"] if step["name"] == "transfer")
    flasher_s = got.flashed.ended - got.flashed.started
    rate = {
        "what": "bytes the bridge wrote to the guest per second of host time (QEMU without "
                "-icount; the link's bytes paced by the host): a harness figure of this host, "
                "not of the node",
        "transfer_frames_in": transfer_frames, "transfer_s": transfer_s,
        "transfer_bytes_per_s": round(transfer_frames * canmirror.WIRE_LEN / transfer_s, 1),
        "flasher_frames_in": written, "flasher_s": round(flasher_s, 3),
        "flasher_bytes_per_s": round(written * canmirror.WIRE_LEN / flasher_s, 1),
    }
    (run.path / "inbound_rate.json").write_text(json.dumps(rate, indent=1) + "\n")
    with capsys.disabled():   # into the job's log
        print(f"\ninbound over the bridge: the transfer's {transfer_frames} FRAME_INs in "
              f"{transfer_s:.2f} s, {rate['transfer_bytes_per_s'] / 1000:.1f} kB/s; the "
              f"flasher's {written} in {flasher_s:.2f} s, "
              f"{rate['flasher_bytes_per_s'] / 1000:.1f} kB/s (host time with QEMU un-icounted: "
              f"a harness figure of this host, not of the node)")

    # After the power-off: the flash read both ways, slot B confirmed and slot A the one before.
    reading = board.readings_agree()
    assert [slot["state"] for slot in reading["slots"]] == ["previous", "confirmed"], reading
    assert reading["metadata"]["event"] == "confirm", reading["metadata"]

    # The next power-on, without a bridge, starts node B as the confirmed image.
    console = board.power_on(ALIVE.format(2))
    path = board.dir / f"run{board.runs}" / "uart0.log"
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"see {path}\n{_tail(console)}"
    assert "select: slot B, the confirmed image, image 2.0.0" in console, f"see {path}"
    assert "I main: hand-off slot B confirmed attempt 0, image 2.0.0, event none" in console
    assert "trial in slot B" not in console and "FATAL" not in console, f"see {path}"


@dataclass
class Refusal:
    """One bridged run of the refused download: the run, the flasher's run, and what the tester
    got from the node after it."""
    run: object
    flashed: object
    pong: bytes
    version: str
    boot: diag.BootInfo


def _refuse(board, ports, bad: Path) -> Refusal:
    board.factory(board.image("node", "a", "1.0.0"))
    with board.bridged(ports) as run:
        started = run.board.wait_for(STARTED, WAIT_S)
        assert started.ended == "matched", f"node A did not start; see {run.path}"
        synced = _wait_until(lambda: run.bridge.counters()["syncs"] >= 1)
        assert synced, f"the bridge wrote no SYNC in {WAIT_S} s; see {run.path}"

        flashed = board.flasher(run, "--slow-link", image=bad)
        # Here, not after the wait below: a node that took the image logs no invalid check, and
        # the report says how far the flasher got.
        assert flashed.report.get("failed_step") == "check", \
            (f"the flasher did not stop at the check ({flashed.report.get('failed_step')}, "
             f"status {flashed.status}); see {flashed.path}\n{flashed.stderr}")
        # The flash task logs the check's verdict as its job ends; the answer may come first.
        logged = run.board.wait_for(CHECK_INVALID, WAIT_S)
        assert logged.ended == "matched", \
            f"no invalid check on the console ({logged.ended}); see {run.path}/uart0.log"
        # Watched for STAY_S of its own seconds after the refusal, not only the moment of the
        # answer: a reset in them is a second start, which the test asserts against (the
        # console's and the bridge's counts).
        alive = _ALIVE_S.findall(logged.uart0)
        assert alive, f"no alive line before the refusal; see {run.path}/uart0.log"
        later = run.board.wait_for(ALIVE.format(int(alive[-1]) + STAY_S), WAIT_S)
        assert later.ended == "matched", \
            f"node A not alive {STAY_S} s after the refusal ({later.ended}); see {run.path}"

        # Node A after the refusal, over the bus: still running and answering, still on A.
        tester = bus_module.open_bus(run.can)
        try:
            tester.send(can.Message(arbitration_id=bus_module.ID_PING, data=b"\x04\x05\x06",
                                    is_extended_id=False))
            pong = bus_module.wait_for(tester, bus_module.is_pong, timeout=ANSWER_S)
        finally:
            tester.shutdown()
        assert pong is not None, f"no pong in {ANSWER_S} s after the refusal; see {run.path}"
        with diag.connect(run.can) as client:
            version = diag.read_version(client)
            boot = diag.read_boot_info(client)
    return Refusal(run, flashed, bytes(pong.data), version, boot)


def test_a_bad_image_is_refused_at_the_check(board, ports):
    image = bytearray(board.image("good", "b", "2.0.0"))
    image[-1] ^= 0x01   # the last payload byte: the digest breaks, the vector table does not
    target = image_format.TARGETS["mps2-an385"]
    assert image_format.verify(bytes(image), target=target).status \
        == image_format.Status.BAD_DIGEST
    assert image_format.linked_slot(bytes(image[image_format.HEADER_SIZE:])) == "B"
    bad = board.image_file(bytes(image))
    got = board.repeat_on_host_stall(lambda: _refuse(board, ports, bad))
    run, report = got.run, got.flashed.report
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    console = run.board.uart0()
    path = run.path / "uart0.log"
    print(f"bridge {counters}")

    # The flasher's report: every step ok up to the check, which the node refused with
    # generalProgrammingFailure; no ECUReset, no linked_slot step (not asked for).
    assert got.flashed.status == 2, (got.flashed.stderr, got.flashed.path)
    assert report["result"] == "failed" and report["failed_step"] == "check", report
    assert [step["name"] for step in report["steps"]] == REFUSED_STEPS, report["steps"]
    assert all(step["ok"] for step in report["steps"][:-1]), report["steps"]
    check = report["steps"][-1]
    assert (check["ok"], check["nrc"], check["nrc_name"]) == \
        (False, 0x72, "GeneralProgrammingFailure"), check
    assert (report["slot"], report["address"]) == ("B", 0x102000), report
    assert report["image"]["path"] == str(bad) and report["image"]["size"] == len(image)

    # The node's console: slot B erased and written, the image found invalid, never committed;
    # one start only.
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"see {path}\n{_tail(console)}"
    assert len(_NODE_START.findall(console)) == 1, f"see {path}"
    assert "download: slot at 0x102000 erased for" in console, f"see {path}"
    assert "committed as the trial" not in console, f"see {path}"
    assert "ECUReset" not in console and "FATAL" not in console, f"see {path}\n{_tail(console)}"

    # Node A after the refusal: answering, on A, confirmed; the bridge saw one start only.
    assert got.pong == b"\x04\x05\x06", got.pong.hex()
    assert got.version == "1.0.0", got.version
    assert (got.boot.slot, got.boot.mode, got.boot.image_version) == ("A", "confirmed", "1.0.0"), \
        got.boot
    assert counters["starts"] == 1 and counters["link_bad"] == 0, counters

    # After the power-off: the flash read both ways, slot A confirmed and slot B WRITING, which
    # no bootloader starts.
    reading = board.readings_agree()
    assert [slot["state"] for slot in reading["slots"]] == ["confirmed", "writing"], reading

    # The next power-on, without a bridge, starts slot A as the confirmed image.
    console = board.power_on(ALIVE.format(2))
    path = board.dir / f"run{board.runs}" / "uart0.log"
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"see {path}\n{_tail(console)}"
    assert "select: slot A, the confirmed image, image 1.0.0" in console, f"see {path}"
    assert "I main: hand-off slot A confirmed attempt 0, image 1.0.0, event none" in console
    assert "active slot A, trial slot none" in console, f"see {path}"
    assert "as a trial" not in console and "FATAL" not in console, f"see {path}"


def test_the_transfer_frames_are_counted_as_lib_isotp_cuts_a_request():
    # The count the inbound figure and the reset report's check rest on: a TransferData request
    # of 1,026 bytes is a first frame and 146 consecutive frames (fcn_tools.flasher's text).
    assert _frames_of_request(1026) == 147
    assert _frames_of_request(7) == 1 and _frames_of_request(8) == 2 and _frames_of_request(13) == 2
    assert _frames_of_request(14) == 3
    assert _transfer_frames(2048, 1024) == 2 * 147
    assert _transfer_frames(1025, 1024) == 147 + 1
