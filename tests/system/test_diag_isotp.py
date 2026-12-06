# SPDX-License-Identifier: MIT
"""Phase 5: the node's ISO-TP (lib/isotp behind app/diag.c) on the bus, frame by frame. The
tester writes the frames itself with python-can (diag_bench.RawLink), because the cases that
matter here are the ones a transport implementation never makes: a wrong sequence number, a
stray consecutive or flow control frame, a new single frame in the middle of a reception, a
first frame larger than the node's buffer, a tester that stops in the middle of a message, a
flow control WAIT, a reserved flow status. What a tester built on can-isotp sees is tested in
test_diag_services.py and test_download.py.

Every case runs on both transports (the UDP bus and SocketCAN vcan0): the node's frames go out
through its transmit queue and the controller model on either, and come back with their
transmit-done reports. Each test then compares the counters the node wrote when it stopped
(lib/isotp's results, frames and ignored frames) with what the tester did, exactly.

The node's parameters (app/diag.h): BS 16, STmin 0, a receive buffer of 1026 bytes, N_As, N_Ar,
N_Bs and N_Cr 1000 ms, up to 4 flow control WAITs accepted in a row, every frame of 8 bytes
padded with 0xCC.

Functional tests: they decide from the frames and the counters. A pause that looks for a frame
that must not come finds none from a correct node, and most such checks need none: the node
answers in the order it receives, so an answer that must not come would come before the next one
the test waits for. The tests that let a timer of the node run out wait BEYOND_TIMEOUT_S, twice
the timer, before they count on it. Only the separation time between the node's consecutive
frames and the ticks the diagnostic task takes for a full queue are timing tolerances (marked
`timing`).

What the tests need from the host is what the protocol asks of any tester, and the protocol's
own timers are accepted as that bound, not counted as timing tolerances: the tester's next frame
within the node's timer while the node waits for it (N_Bs for a flow control, N_Cr for a
consecutive frame: 1000 ms), and a request within S3server (5000 ms) in a session other than
the default one (every request here is made in the default session, where S3server does not
run). A pause inside N_Bs or N_Cr (after the 15th consecutive frame of a block of 16; in
test_the_node_keeps_to_the_tester_s_flow_control after a block, after the WAITs and in full
duplex) is QUIET_IN_TIMER_S, 0.1 s, which leaves the host 0.9 s of the timer for its next
frame; a pause while no timer of the node waits for the tester is diag_bench.QUIET_S, 0.3 s.
The node's own watchdog is accepted as a bound in the same way: the tests that fill the
diagnostic task's queue keep the node's lower tasks off the CPU while the tester sends a
burst, and need the host to deliver it within SPIN_BOUND_S, 0.3 s.
"""
from __future__ import annotations

import time

import pytest

from diag_bench import (BEYOND_TIMEOUT_S, PADDING, RawLink, flow_control, is_padded,
                        segments, show, single_frame, start_ready, used_bytes)
from fcn_tools.bus import open_bus, wait_for_id
from fcn_tools.decode import load_database
from fcn_tools.node import EXIT_OK
from fcn_tools.timing import check_timing

#: How long a test looks for a frame that must not come while the node waits for the tester's
#: next frame (N_Bs, N_Cr: 1 s): long against the node's reaction (a few milliseconds), and
#: short enough to leave a loaded host most of the timer for that frame.
QUIET_IN_TIMER_S = 0.1

#: The DTCs of the fault table (app/fault.h): reportSupportedDTC answers 3 + 4 bytes each.
DTC_COUNT = 17
SUPPORTED_DTC_LENGTH = 3 + 4 * DTC_COUNT

#: The node's flow control after a first frame and after every 16 consecutive frames.
NODE_CTS = bytes([0x30, 0x10, 0x00]) + bytes([PADDING] * 5)
NODE_OVFLW = bytes([0x32, 0x00, 0x00]) + bytes([PADDING] * 5)

#: A request of 20 bytes, an FF and 2 CFs, answered 7F 22 13 (ReadDataByIdentifier with more
#: than a DID: incorrectMessageLengthOrInvalidFormat).
LONG_READ = bytes.fromhex("22 F1 86") + bytes(17)
LONG_READ_ANSWER = bytes.fromhex("03 7F 22 13 CC CC CC CC")
TESTER_PRESENT = bytes.fromhex("3E 00")
TESTER_PRESENT_ANSWER = bytes.fromhex("02 7E 00 CC CC CC CC CC")

#: The places of the queue of UDS_Request frames between the receive task and the diagnostic
#: task (APP_DIAG_RX_QUEUE_LENGTH, app/app_tasks.h).
DIAG_RX_QUEUE_LENGTH = 18

#: The frames of overflow_the_diag_queue()'s burst: the FF of a TransferData of 1026 bytes and
#: its first 24 CFs, 7 more than the queue has places for.
BURST_CFS = 24

#: The longest spin of overflow_the_diag_queue() the test accepts. The spin keeps the health
#: task, which kicks the watchdog every 100 ms, off the CPU, and the watchdog resets the node
#: 500 ms after the last kick; a stall of the processing task under 300 ms is no fault for the
#: supervision either (docs/faults.md). The spin starts right after a kick; it took 8 to 154 ms
#: on a heavily loaded host (docs/diagnostics.md).
SPIN_BOUND_S = 0.3

#: The health task's frame, sent in each of its periods right after the kick (app/app.c).
BMS_FAULT_ID = load_database().get_message_by_name("BMS_Fault").frame_id


def check_padding(frames: list[bytes]) -> None:
    """Every frame the node sent has 8 bytes, padded with 0xCC after its N_PCI and data: the
    remaining length of a multi-frame message is followed from its FF to its last CF."""
    remaining = None
    for frame in frames:
        kind = frame[0] >> 4
        if kind == 1:
            remaining = ((frame[0] & 0x0F) << 8 | frame[1]) - 6
        used = used_bytes(frame, remaining)
        if kind == 2:
            remaining -= 7
        assert is_padded(frame, used), f"not padded with 0xCC to 8 bytes: {show(frame)}"


def counts(stats: dict, group: str) -> dict:
    """lib/isotp's counters of `group` without the zeros."""
    return {name: count for name, count in stats["diag"]["isotp"][group].items() if count}


def stop(node) -> dict:
    assert node.stop() == EXIT_OK
    return node.stats()


def test_single_frames_and_frames_the_node_ignores(can_spec, start_node):
    """A single frame is answered with a single frame padded to 8 bytes; an unpadded one (its
    DLC covers its data) is taken as well. Frames shorter than their N_PCI needs, lengths the
    protocol does not allow, reserved N_PCI types, and a CF or an FC that nothing waits for are
    ignored: no answer, a count by reason, and the next request is answered as if they had not
    come."""
    node = start_ready(start_node, can_spec)
    with RawLink(can_spec) as link:
        link.send(single_frame(TESTER_PRESENT))
        assert link.next() == TESTER_PRESENT_ANSWER
        link.send(single_frame(TESTER_PRESENT), pad=False)            # DLC 3
        assert link.next() == TESTER_PRESENT_ANSWER
        ignored = [("02 3E", False, "SHORT"),          # SF_DL 2 in a frame of 2 bytes
                   ("", False, "SHORT"),               # DLC 0
                   ("00 3E 00", True, "LENGTH"),       # SF_DL 0: the CAN FD escape
                   ("08 3E 00 00 00 00 00 00", True, "LENGTH"),   # SF_DL 8 does not fit
                   ("10 07 22 F1 86 00 00 00", True, "LENGTH"),   # FF_DL 7: below FF_DLmin
                   ("40 3E 00", True, "RESERVED_TYPE"),
                   ("F2 3E 00", True, "RESERVED_TYPE"),
                   ("21 3E 00", True, "UNEXPECTED_CF"),  # no reception in progress
                   ("30 00 00", True, "UNEXPECTED_FC")]  # no transmission waits
        for data, pad, _ in ignored:
            link.send(bytes.fromhex(data), pad=pad)
        # The node answers its requests in their order: an answer to one of these frames would
        # come before this one's.
        link.send(single_frame(TESTER_PRESENT))
        assert link.next() == TESTER_PRESENT_ANSWER
        check_padding([bytes(frame.data) for frame in link.received])
    stats = stop(node)
    expected = {}
    for _, _, reason in ignored:
        expected[reason] = expected.get(reason, 0) + 1
    assert counts(stats, "ignored") == expected
    assert counts(stats, "rx_results") == {"OK": 3}
    assert counts(stats, "tx_results") == {"OK": 3}
    assert stats["diag"]["uds"]["requests"]["TesterPresent"] == 3


def test_a_long_request_gets_the_node_s_flow_control_every_16_frames(can_spec, start_node):
    """The node's flow control is CTS with BS 16 and STmin 0 (30 10 00, padded): after the first
    frame and after every 16th consecutive frame, never after the last. The sequence number
    wraps from 15 to 0. The longest request it takes is 1026 bytes; a first frame of 1027 bytes,
    and every first frame with the escape length, get OVFLW (32 00 00) and nothing of their
    message is taken."""
    node = start_ready(start_node, can_spec)
    with RawLink(can_spec) as link:
        # 200 bytes: TransferData in the default session, answered 7F 36 7F. An FF and 28 CFs.
        request = bytes([0x36, 0x01]) + bytes(range(198))
        first, cfs = segments(request)
        assert len(cfs) == 28 and [cf[0] for cf in cfs[14:17]] == [0x2F, 0x20, 0x21]
        link.send(first)
        assert link.next() == NODE_CTS
        for cf in cfs[:15]:
            link.send(cf)
        assert link.quiet(QUIET_IN_TIMER_S) == [], \
            "a flow control before the 16th consecutive frame"
        link.send(cfs[15])
        assert link.next() == NODE_CTS
        for cf in cfs[16:]:
            link.send(cf)
        # The answer is the node's next frame: no flow control after the last CF.
        assert link.next() == bytes.fromhex("03 7F 36 7F CC CC CC CC")

        # The longest message that fits: 1026 bytes, an FF and 146 CFs in blocks of 16.
        request = bytes([0x36, 0x01]) + bytes(1024)
        first, cfs = segments(request)
        link.send(first)
        flow_controls = 0
        for start in range(0, len(cfs), 16):
            assert link.next() == NODE_CTS
            flow_controls += 1
            for cf in cfs[start:start + 16]:
                link.send(cf)
        assert link.next() == bytes.fromhex("03 7F 36 7F CC CC CC CC")
        assert flow_controls == 10

        # One byte more: OVFLW, and its CFs are no reception's.
        first, cfs = segments(bytes([0x36, 0x01]) + bytes(1025))
        link.send(first)
        assert link.next() == NODE_OVFLW
        link.send(cfs[0])
        assert link.quiet() == []
        # The escape first frame: FF_DL 0 and a length of 32 bits. 4096 bytes: OVFLW; 4095 or
        # less is no escape (the 12-bit FF_DL takes it): ignored.
        link.send("10 00 00 00 10 00 36 01")
        assert link.next() == NODE_OVFLW
        link.send("10 00 00 00 0F FF 36 01")
        assert link.quiet() == []
        check_padding([bytes(frame.data) for frame in link.received])
    stats = stop(node)
    assert counts(stats, "rx_results") == {"OK": 2}
    assert stats["diag"]["isotp"]["rx_overflow"] == 2
    assert counts(stats, "frames_out") == {"SF": 2, "FC_CTS": 2 + 10, "FC_OVFLW": 2}
    assert counts(stats, "ignored") == {"UNEXPECTED_CF": 1, "LENGTH": 1}
    assert stats["diag"]["task"]["rx_lost"] == 0
    assert stats["diag"]["task"]["rx_high_water"] <= 16


def receive_message(link: RawLink, first: bytes) -> tuple[int, bytes]:
    """FF_DL and the data of the FF `first`."""
    assert first[0] >> 4 == 1, show(first)
    return (first[0] & 0x0F) << 8 | first[1], first[2:8]


def test_the_node_keeps_to_the_tester_s_flow_control(can_spec, start_node):
    """The node's answer of 71 bytes (reportSupportedDTC: an FF and 10 CFs) follows the tester's
    flow control: a block of BS CFs, then a wait for the next FC; up to 4 FC WAITs in a row and
    then CTS, but a fifth WAIT ends the transmission (N_WFT_OVRN, the node's bound,
    DIAG_TX_WFT_MAX); OVFLW and a reserved flow status end it; no FC at all ends it after N_Bs.
    A request that comes while the node waits for an FC is received (reception and transmission
    are independent), and its answer goes out after the transmission ahead of it."""
    node = start_ready(start_node, can_spec)
    with RawLink(can_spec) as link:
        link.send(single_frame(bytes.fromhex("19 0A")))
        length, data = receive_message(link, link.next())
        assert length == SUPPORTED_DTC_LENGTH and data[:3] == bytes.fromhex("59 0A FF")
        link.send(flow_control(block_size=3))
        cfs = [link.next() for _ in range(3)]
        assert [cf[0] for cf in cfs] == [0x21, 0x22, 0x23]
        assert link.quiet(QUIET_IN_TIMER_S) == [], "more than BS consecutive frames"
        for _ in range(4):
            link.send(flow_control(status=1))
        assert link.quiet(QUIET_IN_TIMER_S) == [], "a consecutive frame after a WAIT"
        link.send(flow_control())
        cfs += [link.next() for _ in range(7)]
        assert [cf[0] for cf in cfs] == [0x20 | sn for sn in range(1, 11)]
        message = data + b"".join(cf[1:] for cf in cfs)
        assert len(message) >= length
        message = message[:length]
        dtcs = [message[3 + 4 * n:6 + 4 * n].hex().upper() for n in range(DTC_COUNT)]
        assert dtcs[0] == "1A0100" and dtcs[-1] == "1B0600", dtcs

        # The ends of a transmission the tester makes: 5 WAITs, a reserved FS, OVFLW, no FC.
        for name, frames in (("WFT_OVRN", [flow_control(status=1)] * 5),
                             ("INVALID_FS", [flow_control(status=3)]),
                             ("BUFFER_OVFLW", [flow_control(status=2)])):
            link.send(single_frame(bytes.fromhex("19 0A")))
            assert link.next()[:2] == bytes([0x10, length])
            for frame in frames:
                link.send(frame)
            # A consecutive frame after it would come before the next first frame (and is
            # counted in frames_out below).
        link.send(single_frame(bytes.fromhex("19 0A")))
        assert link.next()[:2] == bytes([0x10, length])
        assert link.quiet(BEYOND_TIMEOUT_S) == [], "a frame without a flow control"

        # Full duplex: TesterPresent while the node waits for the FC of its answer.
        link.send(single_frame(bytes.fromhex("19 0A")))
        assert link.next()[:2] == bytes([0x10, length])
        link.send(single_frame(TESTER_PRESENT))
        assert link.quiet(QUIET_IN_TIMER_S) == [], "the second answer must wait for the first"
        link.send(flow_control())
        rest = [link.next() for _ in range(10)]
        assert [cf[0] >> 4 for cf in rest] == [2] * 10
        assert link.next() == TESTER_PRESENT_ANSWER
        check_padding([bytes(frame.data) for frame in link.received])
    stats = stop(node)
    assert counts(stats, "tx_results") == {"OK": 3, "WFT_OVRN": 1, "INVALID_FS": 1,
                                           "BUFFER_OVFLW": 1, "TIMEOUT_BS": 1}
    assert counts(stats, "frames_in") == {"SF": 7, "FC_CTS": 3, "FC_WAIT": 9, "FC_OVFLW": 1,
                                          "FC_RESERVED": 1}
    assert counts(stats, "frames_out") == {"SF": 1, "FF": 6, "CF": 20}
    connection = stats["diag"]["connection"]
    assert (connection["responses"], connection["responses_sent"],
            connection["responses_failed"], connection["responses_dropped"]) == (7, 3, 4, 0)


def test_receptions_the_node_ends_and_what_it_does_after(can_spec, start_node):
    """A reception the tester breaks ends without an answer, and the next request is served: a
    consecutive frame with a wrong sequence number (N_WRONG_SN; the CF the reception expected,
    sent afterwards, is no reception's), a single frame or a first frame in the middle of a
    reception (N_UNEXP_PDU: the new message is received and answered), and a tester that stops
    in the middle of its message (N_TIMEOUT_Cr after 1000 ms: its CF afterwards is ignored)."""
    node = start_ready(start_node, can_spec)
    first, cfs = segments(LONG_READ)
    assert len(cfs) == 2
    with RawLink(can_spec) as link:
        link.send(first)
        assert link.next() == NODE_CTS
        link.send(bytes([0x22]) + cfs[0][1:])          # SN 2 where 1 is expected
        link.send(cfs[0])
        # An answer to anything before would come before the next flow control.

        link.send(first)
        assert link.next() == NODE_CTS
        link.send(cfs[0])
        link.send(single_frame(TESTER_PRESENT))          # ends the reception, is received
        assert link.next() == TESTER_PRESENT_ANSWER
        link.send(cfs[1])

        link.send(first)
        assert link.next() == NODE_CTS
        link.send(cfs[0])
        link.send(first)                                 # ends it, starts a new one
        assert link.next() == NODE_CTS
        link.send(cfs[0])
        link.send(cfs[1])
        assert link.next() == LONG_READ_ANSWER

        link.send(first)
        assert link.next() == NODE_CTS
        link.send(cfs[0])
        time.sleep(BEYOND_TIMEOUT_S)                     # N_Cr runs out in the node
        link.send(cfs[1])

        link.send(first)
        assert link.next() == NODE_CTS
        for cf in cfs:
            link.send(cf)
        assert link.next() == LONG_READ_ANSWER
        check_padding([bytes(frame.data) for frame in link.received])
    stats = stop(node)
    assert counts(stats, "rx_results") == {"OK": 3, "WRONG_SN": 1, "UNEXP_PDU": 2,
                                           "TIMEOUT_CR": 1}
    assert counts(stats, "ignored") == {"UNEXPECTED_CF": 3}
    assert stats["diag"]["isotp"]["ff_indications"] == 6


def poll(condition, what: str, timeout: float = 5.0) -> None:
    """Wait for `condition`, a bound only, looking every millisecond: wait_until() looks every
    20 ms, which would make up most of the spin of overflow_the_diag_queue()."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"{what}: not within {timeout} s"
        time.sleep(0.001)


def overflow_the_diag_queue(node, link: RawLink, spec: str) -> None:
    """Make the diagnostic task's queue refuse BURST_CFS + 1 - DIAG_RX_QUEUE_LENGTH frames of a
    reception, then send the reception's next CF and a TesterPresent, and check the node's
    frames: two flow controls and the TesterPresent's answer.

    A tester that keeps to ISO 15765-2 never has more than 16 frames in the queue, so this one
    breaks the protocol on purpose: it sends a first frame and BURST_CFS consecutive frames
    without waiting for a flow control, while `process.hang spin` keeps the processing task
    (priority 5) on the CPU. The diagnostic task (3) then takes nothing, and the receive task
    (7) puts every frame into the queue as it comes, without waiting. The losses do not depend
    on the host's timing: the test ends the spin only once can.status counts every frame of the
    burst received. The controller's thread answers can.status at the start of a pass, so each
    frame it counted was put into the receive FIFO, and its interrupt raised (a signal to the
    process, platform/posix/posix_irq.c), in an earlier pass. The running task's thread takes
    that signal before it runs on, and the receive task it wakes runs before the processing
    task, which therefore sees the spin end only after the whole burst is in the queue or
    refused. So the queue keeps the FF and CFs 1 to 17 and refuses CFs 18 to 24. Once the spin
    ends, the diagnostic task takes them in order and sends its flow control after the FF and
    after CF 16; the tester then sends CF 25 (SN 9 where CF 18's SN 2 is due), which ends the
    reception (N_WRONG_SN), and a TesterPresent, which is answered. The spin also starves the
    health task, which kicks the watchdog: SPIN_BOUND_S says how long it may last."""
    first, cfs = segments(bytes([0x36, 0x01]) + bytes(1024))   # an FF and 146 CFs
    burst = [first] + cfs[:BURST_CFS]
    reader = open_bus(spec)
    with node.sim() as sim:
        try:
            # The health task sends BMS_Fault right after its kick: the spin starts just after
            # a kick, not before the node's first one, which a loaded host can delay by
            # hundreds of milliseconds after the start.
            assert wait_for_id(reader, BMS_FAULT_ID, timeout=5.0) is not None, "no BMS_Fault"
        finally:
            reader.shutdown()
        t_spin = int(sim.process_hang("spin")["t_ns"])
        poll(lambda: sim.process_status()["hung"] == 1, "the processing task spins")
        before = sim.can_status()
        for frame in burst:
            link.send(frame)
        poll(lambda: sim.can_status()["rx"] >= before["rx"] + len(burst),
             "the controller receives the burst")
        after = sim.can_status()
        t_off = int(sim.process_hang("off")["t_ns"])
    spin_s = (t_off - t_spin) / 1e9
    print(f"spin {spin_s * 1000:.1f} ms")
    assert spin_s < SPIN_BOUND_S, \
        f"the host held the spin up for {spin_s * 1000:.0f} ms: the node may be reset"
    # Every frame of the burst reached the receive task: none was dropped on the modelled bus
    # or in the receive FIFO, and nobody else sent a frame meanwhile.
    assert after["rx"] - before["rx"] == len(burst)
    assert (after["wire_overruns"], after["rx_fifo_overruns"]) == \
        (before["wire_overruns"], before["rx_fifo_overruns"])
    assert link.next() == NODE_CTS          # after the FF
    assert link.next() == NODE_CTS          # after CF 16
    link.send(cfs[BURST_CFS])
    # The node answers in the order it receives: an answer to the TransferData would come first.
    link.send(single_frame(TESTER_PRESENT))
    assert link.next() == TESTER_PRESENT_ANSWER
    check_padding([bytes(frame.data) for frame in link.received])


def test_a_frame_the_full_queue_refuses_is_lost_counted_and_ends_its_reception(can_spec,
                                                                               start_node):
    """The receive task never waits on the diagnostic task's queue of 18 frames: a frame the
    queue refuses is lost and counted (diag.task.rx_lost), the reception it belonged to ends
    in lib/isotp with N_WRONG_SN at the next CF after the gap, without an answer, and the next
    request is served (overflow_the_diag_queue() says how the queue is made to refuse frames,
    and why the counts are exact)."""
    node = start_ready(start_node, can_spec)
    with RawLink(can_spec) as link:
        overflow_the_diag_queue(node, link, can_spec)
    stats = stop(node)
    task = stats["diag"]["task"]
    assert task["rx_lost"] == BURST_CFS + 1 - DIAG_RX_QUEUE_LENGTH
    assert task["rx_high_water"] == DIAG_RX_QUEUE_LENGTH
    assert task["tx_done_lost"] == 0
    # The FF and CFs 1 to 17 from the queue, CF 25 and the TesterPresent after it.
    assert counts(stats, "frames_in") == {"SF": 1, "FF": 1, "CF": DIAG_RX_QUEUE_LENGTH}
    assert counts(stats, "rx_results") == {"OK": 1, "WRONG_SN": 1}
    assert counts(stats, "ignored") == {}
    assert counts(stats, "frames_out") == {"SF": 1, "FC_CTS": 2}
    assert stats["diag"]["isotp"]["ff_indications"] == 1


@pytest.mark.timing
@pytest.mark.parametrize("can_spec", ["udp"], indirect=True)
def test_the_diagnostic_task_takes_a_full_queue_two_events_a_tick(can_spec, start_node):
    """The frames a full queue holds are taken at most 2 in a tick (APP_DIAG_EVENTS_PER_TICK):
    with the 18 frames overflow_the_diag_queue() leaves in it, the task finds events left when
    the tick's budget is used up, and waits for the next tick (counted in
    diag.task.budget_waits). Without the cap it would take all 18 in one pass and never wait.
    Timing: a host that held the node up for a tick after every second event would leave no
    budget used up."""
    node = start_ready(start_node, can_spec)
    with RawLink(can_spec) as link:
        overflow_the_diag_queue(node, link, can_spec)
    task = stop(node)["diag"]["task"]
    assert task["rx_lost"] == BURST_CFS + 1 - DIAG_RX_QUEUE_LENGTH
    print("budget waits:", task["budget_waits"])
    check_timing(task["budget_waits"] >= 1, "the diagnostic task never used its tick's budget up")


@pytest.mark.timing
@pytest.mark.parametrize("can_spec", ["udp"], indirect=True)
def test_the_node_keeps_the_separation_time_the_tester_asks_for(can_spec, start_node):
    """With STmin 20 ms (0x14) in the tester's flow control, the node's 10 consecutive frames
    of reportSupportedDTC come no closer than that, as the tester receives them (the node counts
    STmin from the confirmation of the frame before, so the gaps are a little longer). Timing:
    the gaps are measured on the host's clock, which a busy host can bunch up."""
    node = start_ready(start_node, can_spec)
    with RawLink(can_spec) as link:
        link.send(single_frame(bytes.fromhex("19 0A")))
        assert link.next()[0] >> 4 == 1
        link.send(flow_control(stmin=0x14))
        arrivals = []
        for _ in range(10):
            frame = link.next()
            arrivals.append(time.monotonic())
            assert frame[0] >> 4 == 2
    assert node.stop() == EXIT_OK
    gaps = [later - earlier for earlier, later in zip(arrivals, arrivals[1:])]
    print("gaps between the consecutive frames (ms):", [round(gap * 1000, 1) for gap in gaps])
    check_timing(min(gaps) >= 0.016, f"a gap of {min(gaps) * 1000:.1f} ms with STmin 20 ms")
    check_timing(arrivals[-1] - arrivals[0] >= 9 * 0.020 * 0.9,
                 f"9 gaps of {(arrivals[-1] - arrivals[0]) * 1000:.1f} ms in all")
