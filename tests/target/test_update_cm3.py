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
(cm3_can.h, THE LINK'S RECEIVE SIDE). The trial's confirm needs CAN conditions besides the
supervision (error active, no bus off since the period before, a frame acknowledged in every
health period: app/update.h, THE CONFIRM OF A TRIAL). After the update the test asserts the
controller's end state as the bridge's sim port reports it (can.status: error active, both
error counters 0, no bus off, no failed attempt) and the update monitor copied out of the
stopped guest (CONFIRMED, no period with a bus off; when the flasher's routine confirms before
the monitor has judged a period, as it usually does, that figure checks nothing). On a bus no
other node disturbs those hold as the model's verdict. The third case shows that the confirm's
CAN conditions are evaluated and hold the trial back, and that the monitor counts the periods
that fail them. It does not show either condition alone: under no acknowledgement every period
is both unacknowledged and not error active (the monitor counts them equal), so a
confirm that ignored either one would still wait. Each condition on its own is covered by the
host's unit tests (tests/unit/test_update.c).

The unacknowledged trial: node B 2.0.0 staged as the trial with the flash tool, its first start
on a bus where nobody acknowledges (the bridge holds the fault noack from the start and applies
it right behind the trial's first SYNC, as early as the bridge can). The controller goes
error passive at TEC 128 and stays there without bus off (ISO 11898-1's exception for a missing
acknowledgement, app/update.h), completes no frame (a listener on the bus hears nothing), and
the fault is held for twice the trial's 5 s window in the node's own seconds (its alive lines),
so that a fault that did not apply, or a confirm that ignored the CAN conditions, would have
confirmed the trial by then. Then the fault is removed and 22 FD 00, read at once, still finds
the trial WAITING; polled, it finds it CONFIRMED by its own window (no tester confirms it). The
monitor copied out of the stopped guest counts periods without an acknowledged frame and periods
not error active, none with a bus off, and the confirm asked for no earlier than a whole window
after them. A stall of the test of 5 s or more between the fault's removal and the first read
would read CONFIRMED: accepted, rarer than the 500 ms watchdog's exposure that every case has.

The trial with a bus off: node B 2.0.0 staged the same way, and the bridge armed to send
can.inject tx 32 right behind the trial's first SYNC (TargetBoard.bridged()'s arm), once. The
model fails the trial's first 32 attempts: TEC 32 x 8 = 256 goes past 255, so the controller
goes error passive, then bus off, then back to error active after app/can_io.c's hold-off and
lib/can's recovery. The trial's own window confirms it (no tester does), and the test
asserts what does not depend on timing: the command's SIM_DONE; can.status after the confirm,
error active with one bus off; at least three state changes and one bus off in node B's counts;
19 02 FF listing CAN_BUS_OFF (U1001-00) confirmed; and in the monitor, at least one period with
a bus off and the confirm asked for no earlier than a whole window after it. The count of
periods not error active is not asserted: one bus off and its hold-off can fall between two
health periods. If the simulation's command did nothing, or the driver counted no bus off, the
monitor would count no period with a bus off. The bus off falls in the trial's first period,
which as a rule also fails the other CAN conditions (unacknowledged, not error active), so the
window shows as requested_period = periods_needed + 1, not as a window restart, and, as with the
third case, the bus-off condition alone is left to tests/unit/test_update.c.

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
inbound_rate.json for the update) stay in the test's work directory. The unacknowledged trial
and the trial with a bus off, which cause no start of their own and run no flasher, are
repeated once for a WATCHDOG start only. The power-on after the update and after the refusal,
until the node has been alive 2 s, is repeated alone for one, from the flash file the bridged
run left (power_on(repeat=True)).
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
from fcn_tools import canbridge, canmirror, cm3node, diag, elf, simctl
from fcn_tools import image as image_format
from fcn_tools import tester as tester_module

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
#: How long the client waits for one answer of the sim port (test_bus_cm3.py).
SIM_TIMEOUT_S = 2.0
#: Between two polls of a wait (can.status, or 22 FD 00).
POLL_S = 0.05
#: How long the noack fault is held once the controller is error passive, in the node's own
#: seconds (its alive lines): twice the trial's window (UPDATE_CONFIRM_AFTER_S, app/update.h).
#: Counted in guest time, not host time: QEMU runs without -icount, and a loaded host runs the
#: guest slower than the wall clock.
NOACK_HOLD_S = 2 * 5
#: How long the tester's socket must stay quiet before the silence is judged, and how long a
#: silent node is listened to (as in test_bus_cm3.py's assert_silent(), but for 1 s, not 0.5 s).
QUIET_S = 0.3
SILENT_S = 1.0
#: The trial's line once its own window has confirmed it (app.c).
WINDOW_CONFIRMED = r"I app: confirmed: slot B, image 2\.0\.0, is the active image"
#: The command the bridge sends behind the trial's first SYNC in the bus-off case: 32 failed
#: attempts, 32 x 8 = 256 > 255 on TEC, bus off once (app/update.h).
INJECT_BUS_OFF = "can.inject tx 32"
#: CAN_BUS_OFF's DTC, U1001-00 (app/fault.h).
CAN_BUS_OFF_DTC = 0xD00100
#: A DTC status's confirmedDTC bit (ISO 14229-1), which CAN_BUS_OFF sets at its first failing
#: cycle (confirmation threshold 1, app/fault.c) and keeps once healed.
DTC_CONFIRMED = 0x08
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
    flasher's run, the bridge's counters around the flasher, the controller's can.status after
    the confirm, and node B's counts, published CAN status and update monitor at the end."""
    run: object
    pong: bytes
    version: str
    boot: diag.BootInfo
    flashed: object
    before: dict
    after: dict
    status: dict
    stats: dict[str, int]
    published: dict
    monitor: dict


def _wait_confirm_recorded(run, image: elf.ElfFile) -> None:
    """Until the health task's update monitor records the confirm, read in the running guest.
    The flash task writes the CONFIRM record and logs it, and 22 FD 00 shows it from then on;
    the health task takes the result at its next period (app.c), so a copy taken as soon as
    those show it can still read CONFIRMING. Only the state is read here, one byte that a copy
    of a running guest cannot tear."""
    deadline = time.monotonic() + WAIT_S
    while (state := cm3node.read_update_monitor(run.board, image,
                                                run.path / "monitor.bin")["state"]) != "CONFIRMED":
        if time.monotonic() >= deadline:
            pytest.fail(f"the monitor did not record the confirm in {WAIT_S} s: {state}; see "
                        f"{run.path}", pytrace=False)
        time.sleep(POLL_S)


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
        with simctl.SimControl(run.sim, timeout=SIM_TIMEOUT_S) as sim:
            status = sim.can_status()
        _wait_confirm_recorded(run, image_b)
        run.board.stop()
        stats = cm3node.read_can_stats(run.board, image_b, run.path / "stats.bin")
        published = cm3node.read_can_status(run.board, image_b, run.path / "status.bin")
        monitor = cm3node.read_update_monitor(run.board, image_b, run.path / "monitor.bin")
    return Update(run, bytes(pong.data), version, boot, flashed, before, after, status, stats,
                  published, monitor)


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
    print(f"bridge {counters}; node B {stats}; can.status {got.status}; published "
          f"{got.published}; monitor {got.monitor}")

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

    # The controller at the end, on a bus no other node disturbs: error active, nothing counted
    # against it, no bus off and no failed attempt (can.status, through the bridge's sim port),
    # and the same state in the status its pass published for the node's tasks.
    status = got.status
    assert (status["state"], status["tec"], status["rec"]) == ("active", 0, 0), status
    assert (status["bus_off"], status["tx_failed"]) == (0, 0), status
    assert (got.published["state"], got.published["tec"], got.published["rec"]) == \
        ("active", 0, 0), got.published
    # The update monitor of node B: the trial confirmed, no period with a bus off. When the
    # flasher's routine confirms before the monitor has judged a period (periods 0, the usual
    # case), bus_off_periods checks nothing; the third case shows the window's judging.
    monitor = got.monitor
    assert monitor["state"] == "CONFIRMED" and monitor["have_handoff"], monitor
    assert monitor["bus_off_periods"] == 0, monitor
    assert monitor["by_routine"] == (report["confirmed_by"] == "routine"), \
        (monitor, report["confirmed_by"])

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
    console = board.power_on(ALIVE.format(2), repeat=True)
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
    console = board.power_on(ALIVE.format(2), repeat=True)
    path = board.dir / f"run{board.runs}" / "uart0.log"
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"see {path}\n{_tail(console)}"
    assert "select: slot A, the confirmed image, image 1.0.0" in console, f"see {path}"
    assert "I main: hand-off slot A confirmed attempt 0, image 1.0.0, event none" in console
    assert "active slot A, trial slot none" in console, f"see {path}"
    assert "as a trial" not in console and "FATAL" not in console, f"see {path}"


@dataclass
class Unacked:
    """One bridged run of the trial under noack: the run, can.status once error passive and at
    the end of the hold, what a listener heard of the node then, 22 FD 00 right after the
    fault's removal and once CONFIRMED, can.status at the end, and node B's published CAN status,
    update monitor and counts in the stopped guest."""
    run: object
    passive: dict
    held: dict
    heard: list
    waiting: diag.BootInfo
    confirmed: diag.BootInfo
    last_status: dict
    published: dict
    monitor: dict
    stats: dict[str, int]


def _wait_status(sim: simctl.SimControl, reached) -> dict:
    """Poll can.status until `reached(status)` holds; fail with the last status."""
    deadline = time.monotonic() + WAIT_S
    while not reached(status := sim.can_status()):
        if time.monotonic() >= deadline:
            pytest.fail(f"the controller did not get there in {WAIT_S} s: {status}",
                        pytrace=False)
        time.sleep(POLL_S)
    return status


def _unacked(board, ports, image_b: elf.ElfFile) -> Unacked:
    board.factory(board.image("node", "a", "1.0.0"))
    board.stage(board.image("node", "b", "2.0.0"))
    tester = bus_module.open_bus(f"udp:{ports.bus}")
    try:
        with board.bridged(ports, fault="noack") as run:
            started = run.board.wait_for(STARTED, WAIT_S)
            assert started.ended == "matched", f"node B did not start; see {run.path}"
            with simctl.SimControl(run.sim, timeout=SIM_TIMEOUT_S) as sim:
                # Sixteen failed attempts take TEC to 128; the exception for a missing
                # acknowledgement keeps it there, error passive, never bus off.
                passive = _wait_status(sim, lambda status: status["state"] == "passive")
                alive = _ALIVE_S.findall(run.board.uart0())
                since = int(alive[-1]) if alive else 0
                hold = run.board.wait_for(ALIVE.format(since + NOACK_HOLD_S), WAIT_S)
                assert hold.ended == "matched", (f"node B not alive {NOACK_HOLD_S} s into the "
                                                 f"fault ({hold.ended}); see {run.path}")
                held = sim.can_status()
                # What the node sent before the fault, if anything, arrives first; then nothing.
                bus_module.drain(tester, quiet=QUIET_S, timeout=WAIT_S)
                heard = bus_module.collect(tester, SILENT_S)

                sim.can_fault("none")
                with diag.connect(run.can) as client:
                    waiting = diag.read_boot_info(client)
                    deadline = time.monotonic() + WAIT_S
                    while (confirmed := diag.read_boot_info(client)).confirm_state != "CONFIRMED":
                        if time.monotonic() >= deadline:
                            pytest.fail(f"the trial was not confirmed in {WAIT_S} s after the "
                                        f"fault: {confirmed}; see {run.path}", pytrace=False)
                        time.sleep(POLL_S)
                last_status = sim.can_status()
            _wait_confirm_recorded(run, image_b)
            run.board.stop()
            published = cm3node.read_can_status(run.board, image_b, run.path / "status.bin")
            monitor = cm3node.read_update_monitor(run.board, image_b, run.path / "monitor.bin")
            stats = cm3node.read_can_stats(run.board, image_b, run.path / "stats.bin")
    finally:
        tester.shutdown()
    return Unacked(run, passive, held, heard, waiting, confirmed, last_status, published, monitor,
                   stats)


def test_a_trial_nobody_acknowledges_does_not_confirm_until_heard(board, ports):
    image_b = elf.read(board.build["node_b.elf"])
    got = board.repeat_on_watchdog(lambda: _unacked(board, ports, image_b))
    run, monitor = got.run, got.monitor
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    console = run.board.uart0()
    path = run.path / "uart0.log"
    print(f"passive {got.passive}; held {got.held}; last {got.last_status}; published "
          f"{got.published}; monitor {monitor}; node B {got.stats}; bridge {counters}")

    # The trial's only start, with the fault held from its first SYNC on.
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"see {path}\n{_tail(console)}"
    assert "select: slot B as a trial, attempt 1 of 3, image 2.0.0" in console, f"see {path}"
    assert "I main: hand-off slot B trial attempt 1, image 2.0.0, event none" in console
    assert "FATAL" not in console, f"see {path}\n{_tail(console)}"
    at_sync = run.bridge.at_sync()
    assert [(a.start, a.command, a.held, a.error) for a in at_sync] == \
        [(1, "can.fault noack", True, None)], at_sync
    assert counters["starts"] == 1 and counters["held_faults"] == 1, counters

    # Under the fault: error passive at TEC 128, never bus off, and no frame of the node on the
    # bus (the model completes none without an acknowledgement).
    assert (got.passive["tec"], got.passive["fault"]) == (128, "noack"), got.passive
    held = got.held
    assert (held["state"], held["tec"], held["bus_off"], held["fault"]) == \
        ("passive", 128, 0, "noack"), held
    assert got.heard == [], f"{len(got.heard)} frames of the node under noack: {got.heard[:3]}"

    # Right after the fault: still the trial, still waiting, twice its window after it started.
    waiting = got.waiting
    assert (waiting.slot, waiting.mode, waiting.attempt, waiting.image_version) == \
        ("B", "trial", 1, "2.0.0"), waiting
    assert waiting.confirm_state == "WAITING", waiting
    # Then confirmed by its own window, with no tester's routine: the bus heard it again.
    assert (got.confirmed.slot, got.confirmed.confirm_state) == ("B", "CONFIRMED"), got.confirmed
    assert re.search(WINDOW_CONFIRMED, console), f"see {path}\n{_tail(console)}"
    assert (got.last_status["state"], got.last_status["bus_off"]) == ("active", 0), \
        got.last_status
    assert got.published["state"] == "active", got.published

    # The monitor: the fault's periods counted against the trial, unacknowledged and not error
    # active, none with a bus off, and the confirm asked for a whole window after the last of
    # them.
    assert monitor["state"] == "CONFIRMED" and not monitor["by_routine"], monitor
    assert monitor["unacked_periods"] >= 1 and monitor["not_active_periods"] >= 1, monitor
    # Without an acknowledgement nearly every period fails both conditions (the counts were
    # equal in every run seen), so this case cannot tell them apart; tests/unit/test_update.c
    # holds each alone. Not asserted equal: a period that ends while TEC still climbs to 128
    # would be unacknowledged yet error active.
    assert monitor["bus_off_periods"] == 0, monitor
    assert monitor["requested_period"] >= monitor["periods_needed"] + monitor["unacked_periods"], \
        monitor
    assert got.stats["bus_off_events"] == 0, got.stats

    # After the power-off: the flash read both ways, slot B confirmed and slot A the one before.
    reading = board.readings_agree()
    assert [slot["state"] for slot in reading["slots"]] == ["previous", "confirmed"], reading


@dataclass
class BusOff:
    """One bridged run of the trial with 32 transmit errors injected behind its first SYNC: the
    run, what the bridge sent behind each SYNC (with the guest's answers), can.status and the
    node's 19 02 FF answer once the trial is confirmed, and node B's counts, published CAN
    status and update monitor in the stopped guest."""
    run: object
    at_sync: list
    status: dict
    dtcs: bytes
    stats: dict[str, int]
    published: dict
    monitor: dict


def _dtc_records(answer: bytes) -> list[tuple[int, int]]:
    """(DTC, status) of each record of a 59 02 answer (59 02, the availability mask, then
    4-byte records), as test_diag_services.py reads them."""
    assert answer[:2] == b"\x59\x02" and (len(answer) - 3) % 4 == 0, answer.hex(" ")
    return [(int.from_bytes(answer[at:at + 3], "big"), answer[at + 3])
            for at in range(3, len(answer), 4)]


def _bus_off(board, ports, image_b: elf.ElfFile) -> BusOff:
    board.factory(board.image("node", "a", "1.0.0"))
    board.stage(board.image("node", "b", "2.0.0"))
    with board.bridged(ports, arm=[(1, INJECT_BUS_OFF)]) as run:
        started = run.board.wait_for(STARTED, WAIT_S)
        assert started.ended == "matched", f"node B did not start; see {run.path}"
        # No tester confirms it: only the trial's own window can.
        confirmed = run.board.wait_for(WINDOW_CONFIRMED, WAIT_S)
        assert confirmed.ended == "matched", \
            f"the trial was not confirmed ({confirmed.ended}); see {run.path}/uart0.log"
        with simctl.SimControl(run.sim, timeout=SIM_TIMEOUT_S) as sim:
            status = sim.can_status()
        with tester_module.Uds(run.can) as uds:
            dtcs = uds.request("19 02 FF").response
        _wait_confirm_recorded(run, image_b)
        at_sync = run.bridge.at_sync()
        run.board.stop()
        stats = cm3node.read_can_stats(run.board, image_b, run.path / "stats.bin")
        published = cm3node.read_can_status(run.board, image_b, run.path / "status.bin")
        monitor = cm3node.read_update_monitor(run.board, image_b, run.path / "monitor.bin")
    return BusOff(run, at_sync, status, dtcs, stats, published, monitor)


def test_a_bus_off_in_the_trial_restarts_its_window(board, ports):
    image_b = elf.read(board.build["node_b.elf"])
    got = board.repeat_on_watchdog(lambda: _bus_off(board, ports, image_b))
    run, monitor = got.run, got.monitor
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    console = run.board.uart0()
    path = run.path / "uart0.log"
    print(f"at SYNC {got.at_sync}; status {got.status}; 19 02 FF {got.dtcs.hex(' ')}; published "
          f"{got.published}; monitor {monitor}; node B {got.stats}; bridge {counters}")

    # The trial's only start, the 32 errors injected once, right behind its first SYNC.
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"see {path}\n{_tail(console)}"
    assert "I main: hand-off slot B trial attempt 1, image 2.0.0, event none" in console
    assert "FATAL" not in console, f"see {path}\n{_tail(console)}"
    assert [(a.start, a.command, a.held, a.error) for a in got.at_sync] == \
        [(1, INJECT_BUS_OFF, False, None)], got.at_sync
    assert got.at_sync[0].reply is not None, f"no SIM_DONE for '{INJECT_BUS_OFF}': {got.at_sync}"
    assert counters["starts"] == 1 and counters["link_bad"] == 0, counters

    # The first 32 attempts failed: TEC 32 x 8 = 256 > 255, bus off once (error passive on the
    # way), then the restart to error active (app/can_io.c's hold-off, lib/can's recovery).
    status = got.status
    assert (status["state"], status["bus_off"]) == ("active", 1), status
    assert got.stats["bus_off_events"] == 1, got.stats
    assert got.stats["state_changes"] >= 3, got.stats
    assert got.published["state"] == "active", got.published

    # The health task's CAN_BUS_OFF went failing (U1001-00): 19 02 FF lists it confirmed.
    listed = dict(_dtc_records(got.dtcs))
    assert listed.get(CAN_BUS_OFF_DTC, 0) & DTC_CONFIRMED, f"19 02 FF: {got.dtcs.hex(' ')}"

    # The monitor: at least one period with the bus off against the trial, and the confirm
    # asked for no earlier than a whole window after it, by the trial's own window. Not asserted:
    # not_active_periods (the bus off and its hold-off can fall between two health periods,
    # design D12) and late_resyncs (ordinary TIMER1 latency, not a stall).
    assert monitor["state"] == "CONFIRMED" and not monitor["by_routine"], monitor
    assert monitor["bus_off_periods"] >= 1, monitor
    assert monitor["requested_period"] >= monitor["periods_needed"] + monitor["bus_off_periods"], \
        monitor

    # After the power-off: the flash read both ways, slot B confirmed and slot A the one before.
    reading = board.readings_agree()
    assert [slot["state"] for slot in reading["slots"]] == ["previous", "confirmed"], reading


def test_the_transfer_frames_are_counted_as_lib_isotp_cuts_a_request():
    # The count the inbound figure and the reset report's check rest on: a TransferData request
    # of 1,026 bytes is a first frame and 146 consecutive frames (fcn_tools.flasher's text).
    assert _frames_of_request(1026) == 147
    assert _frames_of_request(7) == 1 and _frames_of_request(8) == 2 and _frames_of_request(13) == 2
    assert _frames_of_request(14) == 3
    assert _transfer_frames(2048, 1024) == 2 * 147
    assert _transfer_frames(1025, 1024) == 147 + 1
