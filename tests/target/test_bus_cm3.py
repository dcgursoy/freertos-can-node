# SPDX-License-Identifier: MIT
"""Bus faults on the Cortex-M3 node: the host's bus-fault tests (tests/system/test_can_faults.py)
against node A in QEMU, on the test's UDP bus through the bridge (TargetBoard.bridged(),
conftest.py; fcn_tools.canbridge).

The bridge serves the host node's simulation control protocol on its sim port, so the test drives
it with the same client, fcn_tools.simctl.SimControl. A command the guest has to carry out goes to
it as a SIM packet over UART1 (cm3_link.h), behind the frames already queued for it; the guest's
next pass of lib/can's controller model applies it (cm3_can.h, THE SIMULATION) and answers with a
SIM_DONE that carries the controller's state, error counters and counts, which the bridge turns
into can.status's reply under the host's keys. Nothing in the node's application sees a SIM: the
fault is the simulated bus's, and the node reacts to it through its ordinary driver path
(app/can_io.c: the transmit queue's hold-off, the restart request, the recall of stale values),
here running on the target for the first time.

Each test is one bridged run of node A, adopted from lib/boot's factory state, with the test as a
second participant on the bus (a tester) and a SimControl client:

  - a shorted bus takes the node bus off again and again (three times at least, a bounded wait
    for the outcome), it receives nothing and the bus is silent; once the short is removed, its
    frames come back, the first one fresh, it is error active below TEC 128 and answers a ping;
    the console holds one recovery request per bus off;
  - a bus held dominant takes the node error passive by its receive counter, never bus off; it
    is silent and loses what the tester sends; once released its frames come back fresh, and
    the first frame it receives makes it error active again;
  - five destroyed transmissions raise the failed attempts by exactly five; the node stays error
    active and never goes bus off, and every heartbeat it produced reached the bus in order but
    the values it replaced before they went out (the transmit queue's own count, copied out of
    the stopped guest);
  - three destroyed receptions never reach the application: the ping after them is the first
    one answered;
  - with nobody acknowledging, the node goes error passive at TEC 128, never bus off, keeps
    trying and is silent; once acknowledged again its frames come back fresh, and it is error
    active;
  - the bridge holds a bus fault through a reset of the node (QMP system_reset): the new start
    gets it right behind its SYNC and is unacknowledged again.

The first five are the host's bus faults (test_can_faults.py); the last is the one thing the
bridge does differently, which tests/python/test_canbridge.py shows only with a fake guest. In
the four that hold a fault, the transmit queue takes frames back out of the mailboxes while it is
in force (can.status's tx_aborted rises): at every bus off, and whenever a newer value replaces
one that waits there.

Each run also checks the link: every SIM the bridge wrote was carried out by the guest (none
refused) and answered, nothing bad on the link in either direction, nothing lost on its way to
the guest, and no frame dropped from the node's transmit ring.

QEMU runs without -icount: no time here is a figure. A wait is for an outcome, with a timeout far
above what it needs. A run is repeated once, from factory state, when its only fault is a start
after a WATCHDOG reset (conftest.py, repeat_on_watchdog()). Every run's files (uart0.log,
qemu.log, uart1.bin, canbridge.json) stay in the test's own directory of the artifacts,
<artifacts>/<test name>/run<N>/, which CI uploads.
"""
from __future__ import annotations

import contextlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import can
import pytest

from fcn_tools import bus as bus_module
from fcn_tools import canbridge, cm3node, elf, simctl
from fcn_tools.bus import ID_PING, collect, collect_count, is_pong, is_status, status_fields

from test_node_cm3 import MAX_SUPERSEDED, SLOTS, SlotCounts, _check_starts, slot_counts

pytestmark = [pytest.mark.target, pytest.mark.timeout(600)]

#: How long a wait for an outcome may take (the node's start and SYNC, a state of its
#: controller, frames on the bus): far above what it needs; never a figure.
WAIT_S = 60.0
#: How long the client waits for one answer of the sim port: a SIM waits behind the frames
#: already queued for the guest, a handful in these tests.
SIM_TIMEOUT_S = 2.0
#: Between two can.status polls of a wait: each one is a SIM and a SIM_DONE on the link.
POLL_S = 0.02
#: How long the tester's socket must stay quiet before the silence is judged: what the node sent
#: before the fault (in its transmit ring, the link's buffers, the bridge) arrives first.
QUIET_S = 0.3
#: How long a silent node is listened to.
SILENT_S = 0.5
#: The largest step between two heartbeat counters right after a fault is removed. A value
#: that waited in a mailbox through the fault is followed by a step of about the fault's length
#: in the node's periods. A host that holds QEMU up leaves smaller steps of its own: values the
#: node replaced before they went out, at most MAX_SUPERSEDED in a run (test_node_cm3.py), so
#: a step of MAX_SUPERSEDED + 1 at most; twice that is the bound.
FRESH_MAX_STEP = 2 * (MAX_SUPERSEDED + 1)
#: How many heartbeats the node must produce while a fault is in force before the test removes
#: it: twice FRESH_MAX_STEP, so that a value held through the fault shows a step that fails.
#: Counted in the node's periods, not in host time: QEMU runs without -icount, and on a loaded
#: host the guest's tick has been measured at about half of host time, so that the 0.8 s of
#: assert_silent() lasted only 35 to 42 periods of a noack fault.
FAULT_PERIODS = 2 * FRESH_MAX_STEP
#: Destroyed transmissions of the second test (the host's count, test_can_faults.py).
INJECTED_TX = 5
#: Frames the node sends after them before the run ends: about a third of a second of the
#: node's telemetry, so that the heartbeats on the bus span much more than the errors.
RUN_ON_FRAMES = 100

_RECOVERY = "W can: bus off: requesting recovery"


def ping(payload: bytes) -> can.Message:
    return can.Message(arbitration_id=ID_PING, data=payload, is_extended_id=False)


@dataclass
class Run:
    """What one bridged run of node A left: the run, the controller's last can.status, the
    node's counts and its heartbeat slot's counters in the stopped guest, the bridge's counters
    at its close, what the test's own body returned, the frames a bus reader heard (if the test
    asked for one) and what the tester's socket lost."""
    run: object
    last_status: dict
    can_stats: dict[str, int]
    heartbeat: SlotCounts
    bridge: dict
    result: object
    heard: list[can.Message]
    tester_overflow: int


def _wait_synced(run) -> None:
    """Until the bridge has answered the node's ONLINE with SYNC: from then on a SIM reaches it,
    behind the SYNC."""
    deadline = time.monotonic() + WAIT_S
    while not run.bridge.synced:
        if time.monotonic() >= deadline or not run.board.running():
            pytest.fail(f"node A was not synced in {WAIT_S} s; see {run.path}", pytrace=False)
        time.sleep(0.05)


def _attempt(board, ports, image: elf.ElfFile, body: Callable, read_bus: bool) -> Run:
    """One bridged run of node A from factory state: body(run, sim, tester) once the node is
    synced, then its last can.status, the CPU stopped and its counts copied out, and the power
    off. With `read_bus`, a thread reads the tester's bus from before the node starts until the
    end (bus_module.BusReader), and body() must not read it itself."""
    board.factory(board.image("node", "a"))
    tester = bus_module.open_bus(f"udp:{ports.bus}")
    try:
        with contextlib.ExitStack() as stack:
            reader = stack.enter_context(bus_module.BusReader(tester)) if read_bus else None
            with board.bridged(ports) as run:
                _wait_synced(run)
                with simctl.SimControl(run.sim, timeout=SIM_TIMEOUT_S) as sim:
                    first = sim.can_status()
                    assert (first["state"], first["fault"]) == ("active", "none"), first
                    result = body(run, sim, tester)
                    last_status = sim.can_status()
                run.board.stop()
                can_stats = cm3node.read_can_stats(run.board, image, run.path / "can_stats.bin")
                heartbeat = slot_counts(run.board, image, SLOTS["BMS_Heartbeat"],
                                        run.path / "slot.bin")
            # Written when the bridge closed, after QEMU ended: with the frames it still
            # took from the guest then, which the reader below hears too.
            bridge = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
            heard = reader.stop() if reader is not None else []
        tester_overflow = bus_module.receive_overflow(tester)
    finally:
        tester.shutdown()
    return Run(run, last_status, can_stats, heartbeat, bridge, result, heard, tester_overflow)


def _run(board, ports, body: Callable, read_bus: bool = False, starts: int = 1) -> Run:
    image = elf.read(board.build["node_a.elf"])
    got = board.repeat_on_watchdog(lambda: _attempt(board, ports, image, body, read_bus))
    print(f"last can.status {got.last_status}; node {got.can_stats}; heartbeat {got.heartbeat}; "
          f"bridge {got.bridge}")
    _check_run(got, starts)
    return got


def _check_run(got: Run, starts: int) -> None:
    """What every run must show besides its own test's outcome: `starts` starts and no fatal
    error, and a link that lost nothing and carried every SIM to a guest that carried it out.
    A reset the node does not ask for itself (QMP system_reset) records no reason in the
    retained cell, so every start reports POWER_ON (plat_retained.h)."""
    path: Path = got.run.path
    console = got.run.board.uart0()
    _check_starts(console, path / "uart0.log", ["POWER_ON"] * starts)
    assert "FATAL" not in console, f"see {path}/uart0.log"
    stats, counters = got.can_stats, got.bridge
    assert counters["starts"] == starts, counters
    # Every SIM the bridge wrote reached the guest, which carried it out (none refused for an
    # unknown op or a full queue), and its SIM_DONE answered it. The guest's counts are its
    # last start's: after a reset they leave out the SIMs of the start before (the test that
    # resets the node checks those).
    assert counters["sims"] > 0 and stats["sim_refused"] == 0, (stats, counters)
    assert counters["sims"] == counters["sim_done"], counters
    if starts == 1:
        assert stats["sim_applied"] == counters["sims"], (stats, counters)
    assert (counters["sim_unmatched"], counters["sim_expired"]) == (0, 0), counters
    # Nothing bad on the link either way, nothing lost to or from the guest.
    assert (stats["link_bad"], stats["rx_before_sync"], stats["mirror_dropped"]) == (0, 0, 0), \
        stats
    assert (counters["link_bad"], counters["transport_overflow"], counters["bus_rx_overflow"],
            counters["bus_tx_failed"]) == (0, 0, 0, 0), counters
    assert got.last_status["link_bad"] == 0 and got.last_status["rx_before_sync"] == 0, \
        got.last_status


def wait_status(sim: simctl.SimControl, reached: Callable[[dict], bool]) -> dict:
    """Poll the controller's status until `reached(status)` holds; fail with the last status."""
    deadline = time.monotonic() + WAIT_S
    while True:
        status = sim.can_status()
        if reached(status):
            return status
        if time.monotonic() > deadline:
            pytest.fail(f"the controller did not get there within {WAIT_S} s: {status}",
                        pytrace=False)
        time.sleep(POLL_S)


def assert_silent(tester: can.BusABC) -> None:
    """Nothing from the node reaches the bus. What it sent before the fault is let through
    first: the tester's socket is read until it has been quiet for QUIET_S."""
    bus_module.drain(tester, quiet=QUIET_S, timeout=WAIT_S)
    heard = collect(tester, SILENT_S, keep=lambda m: is_status(m) or is_pong(m))
    assert heard == [], f"{len(heard)} frames of the node on a faulty bus, the first {heard[0]}"


def assert_back_fresh(tester: can.BusABC) -> None:
    """The node's heartbeat is back after a fault, and its first value is the current one, not
    one that waited in a mailbox through the fault (FRESH_MAX_STEP): counters and ticks go up,
    by steps no larger than that. The ticks are compared modulo 2^32: the guest's tick count
    starts 20 s before it wraps (configINITIAL_TICK_COUNT), and a wait here may outlast that."""
    frames = collect_count(tester, 10, keep=is_status, timeout=WAIT_S)
    assert len(frames) == 10, f"{len(frames)} heartbeats in {WAIT_S} s after the fault"
    fields = [status_fields(frame) for frame in frames]
    steps = [(c0, c1) for (c0, t0), (c1, t1) in zip(fields, fields[1:])
             if not (1 <= c1 - c0 <= FRESH_MAX_STEP and 0 < (t1 - t0) % 2**32 < 2**31)]
    assert not steps, f"heartbeat counters and ticks after the fault {fields}"


def assert_recalled(before: dict, held: dict) -> None:
    """The transmit queue took frames back out of the mailboxes while the fault was in force
    (can.status's tx_aborted, the controller's count): it asks for that at every bus off, and
    whenever a newer value replaces one that waits in a mailbox (lib/can/can_txq.c), which a
    fault held for FAULT_PERIODS gives it reason to do many times over. A recall that aborts
    nothing leaves the count where it was, even in a run where no heartbeat happened to wait in
    a mailbox for assert_back_fresh() to catch."""
    assert held["tx_aborted"] > before["tx_aborted"], \
        f"no frame taken back from the mailboxes during the fault: {before} then {held}"


def heartbeats_produced(run, image: elf.ElfFile) -> int:
    """The heartbeat slot's count of values produced, copied out of the running guest. Only the
    transmit queue writes it, one value a period, so a copy taken while the guest runs is a
    count the node has passed."""
    counts = slot_counts(run.board, image, SLOTS["BMS_Heartbeat"], run.path / "produced.bin")
    return counts.produced


def hold_fault(run, image: elf.ElfFile, since: int) -> None:
    """Return once the node has produced FAULT_PERIODS heartbeats more than `since`, a count
    read after the fault was in force: any value it held in a mailbox from before the fault is
    then that far behind the current one (FRESH_MAX_STEP)."""
    deadline = time.monotonic() + WAIT_S
    while (produced := heartbeats_produced(run, image)) < since + FAULT_PERIODS:
        if time.monotonic() >= deadline:
            pytest.fail(f"node A produced {produced - since} heartbeats in {WAIT_S} s under the "
                        f"fault; see {run.path}", pytrace=False)
        time.sleep(0.05)


# ----------------------------------------------------------------------------- shorted bus


def test_a_shorted_bus_takes_the_node_bus_off_and_it_returns_by_itself(board, ports):
    image = elf.read(board.build["node_a.elf"])

    def body(run, sim, tester):
        before = sim.can_status()
        sim.can_fault("short")
        since = heartbeats_produced(run, image)
        # Bus off, recovery after the hold-off, bus off again because the short is still
        # there, with the hold-off doubling each time (100, 200, 400 ms ...).
        shorted = wait_status(sim, lambda s: s["bus_off"] >= 3)
        assert shorted["rx"] == 0 and shorted["fault"] == "short", shorted
        assert_silent(tester)
        hold_fault(run, image, since)
        assert_recalled(before, sim.can_status())

        sim.can_fault("none")
        # The node is somewhere in a hold-off of at most 1.6 s; after it, it is back.
        assert_back_fresh(tester)
        back = wait_status(sim, lambda s: s["state"] == "active")
        assert back["tec"] < 128 and back["fault"] == "none", back

        # And it still answers.
        tester.send(ping(b"\x42"))
        pong = bus_module.wait_for(
            tester, lambda m: is_pong(m) and bytes(m.data) == b"\x42", timeout=WAIT_S)
        assert pong is not None, f"ping not answered after the short; see {run.path}"
        return shorted, back

    got = _run(board, ports, body)
    shorted, back = got.result
    # No further bus off once the short was gone; the controller's count is the driver's, and
    # the transmit task asked for one recovery per bus off.
    assert got.last_status["bus_off"] == back["bus_off"] >= shorted["bus_off"], got.last_status
    assert got.can_stats["bus_off_events"] == back["bus_off"], got.can_stats
    recoveries = re.findall(_RECOVERY, got.run.board.uart0())
    assert len(recoveries) == back["bus_off"], (len(recoveries), back)


# ------------------------------------------------------------------------ bus held dominant


def test_a_bus_held_dominant_stops_all_traffic_without_bus_off(board, ports):
    image = elf.read(board.build["node_a.elf"])

    def body(run, sim, tester):
        before = sim.can_status()
        sim.can_fault("dominant")
        since = heartbeats_produced(run, image)
        # The node sees dominant bits where an idle bus should be recessive: its receive
        # counter climbs until it is error passive. It cannot send, so it never goes bus off.
        held = wait_status(sim, lambda s: s["state"] == "passive")
        assert (held["rec"] >= 128, held["tec"], held["bus_off"], held["fault"]) == \
            (True, 0, 0, "dominant"), held
        assert_silent(tester)

        # A frame from the tester does not reach the node either: the bridge hands it to the
        # guest, whose model loses it to the fault.
        tester.send(ping(b"\x01"))
        lost = wait_status(sim, lambda s: s["rx_lost_fault"] > held["rx_lost_fault"])
        assert (lost["rx"], lost["tx"], lost["bus_off"]) == (held["rx"], held["tx"], 0), \
            (held, lost)
        assert_silent(tester)
        hold_fault(run, image, since)
        assert_recalled(before, sim.can_status())

        sim.can_fault("none")
        assert_back_fresh(tester)
        # Transmitting does not lower the receive counter; the first frame the node receives
        # correctly does, and with it the node is error active again. Nothing but the tester
        # sends to it on this bus.
        assert sim.can_status()["state"] == "passive"
        tester.send(ping(b"\x02"))
        pong = bus_module.wait_for(tester, is_pong, timeout=WAIT_S)
        assert pong is not None and bytes(pong.data) == b"\x02", pong
        back = wait_status(sim, lambda s: s["state"] == "active")
        assert back["rec"] <= 127 and back["bus_off"] == 0, back

    got = _run(board, ports, body)
    assert got.last_status["bus_off"] == 0 and got.can_stats["bus_off_events"] == 0, \
        (got.last_status, got.can_stats)


# ------------------------------------------------------------------------- single bit errors


def test_destroyed_transmissions_raise_the_failed_attempts_and_no_heartbeat_is_lost(board, ports):
    def body(run, sim, tester):
        before = sim.can_status()
        sim.can_inject("tx", INJECTED_TX)
        failed = wait_status(
            sim, lambda s: s["tx_failed"] == before["tx_failed"] + INJECTED_TX)
        # Five errors add 40; every frame that got through since takes 1 off. Bounded by the
        # frames sent, not by how soon this poll came: on a loaded host it can come late.
        sent_since = failed["tx"] - before["tx"]
        assert max(0, 8 * INJECTED_TX - sent_since) <= failed["tec"] <= 8 * INJECTED_TX, \
            (before, failed)
        assert failed["state"] == "active", failed
        # The run goes on well past the errors: RUN_ON_FRAMES more frames.
        wait_status(sim, lambda s: s["tx"] >= failed["tx"] + RUN_ON_FRAMES)
        return before

    got = _run(board, ports, body, read_bus=True)
    before, last = got.result, got.last_status
    # Exactly the five destroyed attempts failed, nothing more, and nothing went bus off.
    # Whether a destroyed frame was sent again is not shown here: the heartbeats below show only
    # that none of the heartbeat's values is missing but those the node replaced, and the
    # queue's counts of frames given up (test_can_faults.py: tx_aborted against its recalls,
    # dropped, expired) are not read out of the guest.
    assert last["tx_failed"] == before["tx_failed"] + INJECTED_TX, (before, last)
    assert last["bus_off"] == 0 and last["state"] == "active", last
    assert got.can_stats["bus_off_events"] == 0, got.can_stats

    # And nothing was lost on the way: the tester heard every frame the bridge sent, and every
    # heartbeat the node sent, in order; the values missing are the ones the node replaced
    # before they went out (its slot's own count; QEMU without -icount lets that happen on a
    # loaded host, test_node_cm3.py), and those are rare.
    assert got.tester_overflow == 0, f"the test's own bus socket lost {got.tester_overflow}"
    assert len(got.heard) == got.bridge["frames_out"], (len(got.heard), got.bridge)
    heartbeats = [status_fields(frame)[0] for frame in got.heard if is_status(frame)]
    counts = got.heartbeat
    assert heartbeats, "no heartbeat on the bus"
    assert counts.produced == counts.sent + counts.superseded + counts.pending, counts
    steps = [(a, b) for a, b in zip(heartbeats, heartbeats[1:]) if b <= a]
    assert not steps, f"heartbeat counters not increasing {steps[:5]}"
    missing = (heartbeats[0] - 1) + sum(b - a - 1 for a, b in zip(heartbeats, heartbeats[1:]))
    assert missing <= counts.superseded, f"{missing} heartbeats missing from the bus, {counts}"
    assert counts.sent <= len(heartbeats) <= counts.sent + counts.pending, \
        f"{len(heartbeats)} heartbeats on the bus, {counts} in the node"
    assert counts.superseded <= MAX_SUPERSEDED, f"{counts} (host load?)"


def test_destroyed_receptions_do_not_reach_the_application(board, ports):
    def body(run, sim, tester):
        before = sim.can_status()
        # Answered once the guest has applied it, so it is in force before the pings below
        # reach the guest.
        sim.can_inject("rx", 3)
        for n in range(3):
            tester.send(ping(bytes([n])))
        # On a real bus the sender would repeat a destroyed frame; this tester does not, so
        # the three frames are simply gone. The fourth one arrives, and its pong is the first.
        tester.send(ping(b"\x99"))
        pong = bus_module.wait_for(tester, is_pong, timeout=WAIT_S)
        assert pong is not None and bytes(pong.data) == b"\x99", pong
        after = sim.can_status()
        assert (after["rx_errors"] - before["rx_errors"], after["rx"] - before["rx"]) == (3, 1), \
            (before, after)
        assert after["rec"] == before["rec"] + 2, (before, after)  # three up, one good down

    _run(board, ports, body)


# ------------------------------------------------------------------------ no acknowledgement


def test_without_acknowledgement_the_node_goes_error_passive_and_never_bus_off(board, ports):
    image = elf.read(board.build["node_a.elf"])

    def body(run, sim, tester):
        before = sim.can_status()
        sim.can_fault("noack")
        since = heartbeats_produced(run, image)
        # Sixteen failed attempts take the transmit counter to 128; from there the exception
        # for a node that is alone on the bus applies and the counter stays where it is.
        passive = wait_status(sim, lambda s: s["state"] == "passive")
        assert passive["tec"] == 128 and passive["fault"] == "noack", passive
        assert_silent(tester)
        later = sim.can_status()
        assert (later["state"], later["tec"], later["bus_off"]) == ("passive", 128, 0), later
        assert later["tx_failed"] > passive["tx_failed"] + 100, (passive, later)  # it keeps trying
        hold_fault(run, image, since)
        assert_recalled(before, sim.can_status())

        sim.can_fault("none")
        assert_back_fresh(tester)
        # One acknowledged frame takes the counter below 128: error active again.
        back = wait_status(sim, lambda s: s["state"] == "active")
        assert back["tec"] < 128 and back["bus_off"] == 0, back

    got = _run(board, ports, body)
    assert got.last_status["bus_off"] == 0 and got.can_stats["bus_off_events"] == 0, \
        (got.last_status, got.can_stats)


# ------------------------------------------------------------------ a held fault and a reset


def test_a_held_fault_outlasts_a_reset_of_the_node(board, ports):
    """The one way the bridge's bus differs from a host node's (docs/can-simulation.md): the
    fault is the bus's, held by the bridge, so a node that starts again finds it still there."""
    image = elf.read(board.build["node_a.elf"])

    def body(run, sim, tester):
        sim.can_fault("noack")
        passive = wait_status(sim, lambda s: s["state"] == "passive")
        assert (passive["tec"], passive["fault"], passive["bus_off"]) == (128, "noack", 0), passive
        # Every SIM so far has been answered: these are the ones the next start does not count.
        sims_before = run.bridge.counters()["sims"]

        # A reset from outside, as by a reset pin: the guest starts again from the bootloader,
        # with a fresh controller, and sends ONLINE with a new nonce. Under noack the node
        # completes no frame and every SIM has been answered, so nothing is on the link in
        # either direction when it resets: every run's link checks (_check_run) hold here too.
        with run.board.qmp() as qmp:
            qmp.execute("system_reset")
        deadline = time.monotonic() + WAIT_S
        while run.bridge.counters()["starts"] < 2:
            if time.monotonic() >= deadline or not run.board.running():
                pytest.fail(f"node A did not start and sync again in {WAIT_S} s; see "
                            f"{run.path}", pytrace=False)
            time.sleep(0.05)

        # The bridge sent the new start the held fault right behind its SYNC, and the new
        # start's controller applied it: unacknowledged again, passive at TEC 128.
        again = wait_status(sim, lambda s: s["state"] == "passive")
        # The new start's count, from after the held fault was in force again: the frames it
        # completed before that pass went out as on a bus without the fault.
        since = heartbeats_produced(run, image)
        assert (again["tec"], again["fault"], again["bus_off"]) == (128, "noack", 0), again
        at_sync = run.bridge.at_sync()
        assert [(a.start, a.command, a.held, a.error) for a in at_sync] == \
            [(2, "can.fault noack", True, None)], at_sync
        assert at_sync[0].reply is not None and at_sync[0].reply["fault"] == "noack", at_sync
        assert_silent(tester)
        hold_fault(run, image, since)
        # The new start's own count: its controller's counts began again at zero.
        assert_recalled(again, sim.can_status())

        sim.can_fault("none")
        assert_back_fresh(tester)
        back = wait_status(sim, lambda s: s["state"] == "active")
        assert back["tec"] < 128 and back["bus_off"] == 0, back
        return sims_before

    got = _run(board, ports, body, starts=2)
    sims_before = got.result
    # The second start carried out every SIM written after it began (the held fault and the
    # test's own), and neither start went bus off.
    assert got.can_stats["sim_applied"] == got.bridge["sims"] - sims_before, \
        (sims_before, got.can_stats, got.bridge)
    assert got.bridge["held_faults"] == 1, got.bridge
    assert got.last_status["bus_off"] == 0 and got.can_stats["bus_off_events"] == 0, \
        (got.last_status, got.can_stats)
