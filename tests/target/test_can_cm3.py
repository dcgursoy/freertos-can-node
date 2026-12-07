# SPDX-License-Identifier: MIT
"""The CAN controller of the Cortex-M3 build (platform/cm3/cm3_can.c: lib/can's controller model
run in the guest's interrupts) in QEMU, through its own test program (tests/cm3/can_selftest.c):
the parts of its contract the node never reaches. The node's driver loads at most one mailbox at a
time there (IRQ 31 preempts the task as soon as a frame is pended), hands over only valid frames,
never more than 8, and asks for an abort only on bus off or a stale mailbox, which a lone node the
model acknowledges never shows. The program loads several mailboxes inside one critical section,
fills all eight, aborts among loaded frames and among frames the model holds, hands over invalid
ones and lets TIMER1's one-shots alone complete two frames; it waits for each check's outcomes
(the model takes bus time), prints the events in the order the FIFO gave them, and its UART1 is
the mirror, read back with fcn_tools.canmirror. UART1 also carries the link's epoch (cm3_can.h,
THE EPOCH): a lone delimiter, then ONLINE, repeated on the shared TIMER1 one-shot while no SYNC
comes, which never does here. Last, the program fills the ring with UART1's transmit interrupt
off and empties it with cm3_can_flush_bounded(), as the node's reset report does with every
interrupt masked.

The console and the mirror are in the artifacts directory, test_can_cm3/. QEMU runs without
-icount; nothing here is a figure.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from fcn_tools import canbits, canmirror, qemu

pytestmark = [pytest.mark.target, pytest.mark.timeout(120)]

#: Far above what the program needs (about a second of guest time); never a figure.
RUN_TIMEOUT_S = 60.0

#: The frames of the ORDER check as (handle, id, extended, remote, dlc), in load order.
ORDER = [(101, 0x300, False, False, 1), (102, 0x100, False, False, 2),
         (103, 0x00080000, True, False, 3), (104, 0x100, False, False, 4),
         (105, 0x002, False, False, 5), (106, 0x100, False, True, 0),
         (107, 0x7FF, False, False, 8)]
#: Their bus order: the base-format 0x002 beats the extended frame whose base identifier is
#: 0x002 (its SRR bit is recessive), which beats 0x100; of the three 0x100 frames the two data
#: frames go in load order and the remote frame last (its RTR bit is recessive); then 0x300 and
#: 0x7FF.
ORDER_ON_BUS = [105, 103, 102, 104, 106, 101, 107]
#: The frames of the ABORT check: three loaded before plat_can_abort_tx(), two after.
ABORT_FRAMES = {301: 0x310, 302: 0x050, 303: 0x320, 304: 0x010, 305: 0x400}
#: The three loaded before the abort are aborted by the pass that serves it, oldest first, before
#: the model sends the two loaded after it, in bus order (by identifier).
ABORT_EVENTS = "301A 302A 303A 304D 305D"
#: Every frame of the program that can be done, as handle: (id, extended, remote, dlc).
FRAMES = {handle: (can_id, ext, rtr, dlc) for handle, can_id, ext, rtr, dlc in ORDER}
FRAMES |= {201 + i: (0x200 + i, False, False, 8) for i in range(8)}
FRAMES |= {211: (0x20B, False, False, 8)}
FRAMES |= {handle: (can_id, False, False, handle - 300) for handle, can_id in ABORT_FRAMES.items()}
FRAMES |= {401: (0x123, False, False, 6)}
FRAMES |= {601 + i: (0x600 + i, False, False, 8) for i in range(8)}
FRAMES |= {609: (0x609, False, False, 8)}
FRAMES |= {503: (0x503, False, False, 3), 701: (0x701, False, False, 8),
           702: (0x702, False, False, 8)}
#: The FLUSH check's frames (can_selftest.c), last on UART1: handle 1000 + i, identifier
#: 0x400 + i % 256, 8 bytes, sent one at a time; 20 bytes each on the wire, 7,600 in all, which
#: the ring of CM3_CAN_MIRROR_RING_BYTES (8 KiB) holds and the 2 KiB one before it did not.
FLUSH = [1000 + i for i in range(380)]
FRAMES |= {handle: (0x400 + (handle - 1000) % 256, False, False, 8) for handle in FLUSH}
#: Bytes of a FRAME_OUT and of an ONLINE on the wire.
FRAME_WIRE = canmirror.WIRE_LEN
ONLINE_WIRE = len(canmirror.encode_online(0))
#: The lines that carry events, in the order the program prints them.
EVENT_LINES = [r"can order: accepted \d+; (.*)", r"can refuse events: (.*)", r"can abort: (.*)",
               r"can abort idle: (.*)", r"can abort model: (.*)",
               r"can invalid: \w+ \w+ \w+; (.*)",
               r"can timer: (.*); wakeups \d+; expires in \d+ counts with \d+ done"]
#: The controller's bit rate (CM3_CAN_BITRATE) and the time base's count (CM3_TIME_NS_PER_COUNT).
BITRATE = 500_000
COUNT_NS = 40
#: The most counts TIMER1 can have left while the TIMER check's two frames are not both done:
#: its next expiry is no later than the end of the frame on the wire, a frame's bus time from the
#: last pass, whether that pass armed it or left an earlier expiry alone (the counts are the
#: model's own times, from the pass's time; cm3_can.c, wake_arm()). Bounded here by both frames,
#: each an 8-byte base-format frame at its worst case of stuff bits, with the 3-bit
#: intermission: 13,500 counts. The 50 ms bound is 1,250,000.
TIMER_CHECK_COUNTS = 2 * (canbits.worst_case_bits(False, False, 8) + 3) * (10**9 // BITRATE) \
    // COUNT_NS


class Console(str):
    """The console of the run, with where it is."""
    path: Path


def _fail(console: Console, message: str) -> None:
    tail = "\n".join(console.splitlines()[-40:])
    pytest.fail(f"{message}; see {console.path}\n{tail}", pytrace=False)


def _line(console: Console, pattern: str) -> re.Match:
    match = re.search(rf"^\[[ 0-9.]+\] I canself: {pattern}$", console, re.MULTILINE)
    if match is None:
        _fail(console, f"/{pattern}/ not on the console")
    return match


def _events(text: str) -> list[tuple[int, str]]:
    """The events of a line, "<handle><letter>" each, as (handle, letter)."""
    assert "(waited out)" not in text, f"outcomes missing: {text}"
    return [(int(event[:-1]), event[-1]) for event in text.split()]


@pytest.fixture(scope="module")
def run(target_build, artifacts_root) -> tuple[Console, canmirror.Mirror]:
    """One QEMU process running the program to its end: the console and the mirror."""
    if not qemu.available():
        message = f"{qemu.QEMU} not found (install it: apt install qemu-system-arm)"
        if os.environ.get("FCN_REQUIRE_TARGET", "0") == "1":
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)
    work = artifacts_root / "test_can_cm3"
    work.mkdir(parents=True, exist_ok=True)
    flash = work / "flash.bin"
    flash.write_bytes(b"\xff" * qemu.DEVICE_SIZE)  # unused by the program; QEMU needs the file
    result = qemu.run(target_build["can_selftest"], flash, work, RUN_TIMEOUT_S,
                      until=r"I canself: can: done|FATAL")
    flash.unlink()
    console = Console(result.uart0)
    console.path = work / "uart0.log"
    if result.ended != "matched" or "FATAL" in console:
        _fail(console, f"the program did not finish ({result.ended})")
    return console, canmirror.read_file(work / "uart1.bin")


@pytest.fixture(scope="module")
def uart1(run, artifacts_root) -> bytes:
    """The bytes the program wrote to UART1 (the run's file)."""
    return (artifacts_root / "test_can_cm3" / "uart1.bin").read_bytes()


def test_frames_loaded_together_go_out_in_bus_order(run):
    console, _ = run
    match = _line(console, r"can order: accepted (\d+); (.*)")
    assert int(match[1]) == len(ORDER)
    assert match[2] == " ".join(f"{handle}D" for handle in ORDER_ON_BUS)
    # Each TX_DONE carries the times of the model's bus (can_selftest.c says which).
    times = _line(console, r"can order times: (\d+) of (\d+) agree")
    assert (int(times[1]), int(times[2])) == (len(ORDER), len(ORDER)), times[0]


def test_the_ninth_frame_is_refused_until_an_event_is_taken(run):
    console, _ = run
    match = _line(console, r"can refuse: accepted (\d+) of 8, ninth (\w+), with 8 events "
                           r"untaken (\w+), after one taken (\w+)(.*)")
    # The tenth is refused after the model has sent all eight (the program waits for that).
    assert (int(match[1]), match[2], match[3], match[4], match[5]) == \
        (8, "refused", "refused", "accepted", "")
    # One event per accepted frame, none for the refused ones (209, 210).
    events = _line(console, r"can refuse events: (.*)")[1]
    assert events == " ".join(f"{handle}D" for handle in [*range(201, 209), 211])


def test_an_abort_takes_the_frames_loaded_before_it_and_only_those(run):
    console, _ = run
    assert _line(console, r"can abort: (.*)")[1] == ABORT_EVENTS
    # An abort with every mailbox empty does not stick to the next frame.
    assert _line(console, r"can abort idle: (.*)")[1] == "401D"


def test_an_abort_takes_the_frames_the_model_holds_but_not_the_one_on_the_wire(run):
    console, _ = run
    text = _line(console, r"can abort model: (.*)")[1]
    events = _events(text)
    # One outcome per frame, the frame loaded after the abort (609) last and done.
    assert sorted(handle for handle, _ in events) == list(range(601, 610)), text
    assert events[-1] == (609, "D"), text
    done = sorted(handle for handle, kind in events[:-1] if kind == "D")
    aborted = sorted(handle for handle, kind in events[:-1] if kind == "A")
    assert len(done) + len(aborted) == 8, text
    # 601 was on the wire when the abort came: a frame on the wire is never taken back, and the
    # model acknowledges it. The abort takes those still waiting, which follow it in bus order
    # (601..608 is their bus order); at least one was still waiting, since the abort follows
    # the pass that handed them over at once and each pass completes at most the frame on the
    # wire (a late pass restarts the timeline, can_ctrl.h: late callers).
    assert done == list(range(601, 601 + len(done))) and done[0] == 601, text
    assert aborted, text


def test_an_invalid_frame_is_accepted_and_aborted(run):
    console, _ = run
    assert _line(console, r"can invalid: (.*)")[1] == "accepted accepted accepted; 501A 502A 503D"


def test_two_timer1_one_shots_in_a_row_both_fire(run):
    console, _ = run
    match = _line(console,
                  r"can timer: (.*); wakeups (\d+); expires in (\d+) counts with (\d+) done")
    # Only TIMER1 completes these frames: the first on the one-shot armed by IRQ 31's pass, the
    # second on the one that pass's successor armed. A one-shot that never fires again leaves
    # 702 waiting.
    assert match[1] == "701D 702D"
    assert int(match[2]) >= 2
    # The one-shot expires by the model's wake-up, not at the 50 ms bound (or an ONLINE's time),
    # which would complete both frames as well: the 40 s node run of test_node_cm3.py is the only
    # other place that shows it. The counts left, not those last armed: a pass leaves an earlier
    # expiry alone, so 0 (already due) is fine. A register value, not a time
    # (TIMER_CHECK_COUNTS). Once both were done at the read, the timer was armed for something
    # else: nothing to say.
    left, done = int(match[3]), int(match[4])
    if done < 2:
        assert left <= TIMER_CHECK_COUNTS, match[0]


def test_the_counts_and_the_isr_agree_with_the_events(run):
    console, _ = run
    events = [event for pattern in EVENT_LINES for event in _events(_line(console, pattern)[1])]
    match = _line(console, r"can stats: done (\d+) aborted (\d+) refused (\d+) mirror dropped "
                           r"(\d+); model tx (\d+) failed (\d+); isr calls (\d+)")
    done, aborted, refused, dropped, model_tx, failed, isr_calls = \
        (int(group) for group in match.groups())
    assert done == sum(kind == "D" for _, kind in events)
    assert aborted == sum(kind == "A" for _, kind in events)
    assert (refused, dropped) == (2, 0)
    # Every TX_DONE is a frame the model transmitted, at the first attempt (a lone node the
    # model acknowledges).
    assert (model_tx, failed) == (done, 0)
    assert 0 < isr_calls <= done + aborted


def test_the_link_opens_with_a_delimiter_and_online_repeated_by_two_timer_one_shots(run, uart1):
    console, mirror = run
    # Three ONLINEs: cm3_can_start()'s and one from each of two TIMER1 one-shots in a row; no
    # SYNC came (UART1 is a file), so nothing was received, stale or not.
    match = _line(console, r"can epoch: onlines (\d+), synced (\d+), before sync (\d+), bad (\d+)")
    onlines, synced, before_sync, bad = (int(group) for group in match.groups())
    assert onlines >= 3 and (synced, before_sync, bad) == (0, 0, 0), match[0]
    # The stream starts with a lone delimiter, then ONLINE: a packet the reset cut short cannot
    # swallow it. Every control packet is this start's ONLINE; the repeats go on after the line
    # until the power-off, so there may be more than the line counted.
    assert mirror.control, "no control packet on UART1"
    nonce = mirror.control[0].value.nonce
    assert uart1.startswith(b"\0" + canmirror.encode_online(nonce)), uart1[:16].hex()
    assert {packet.value for packet in mirror.control} == {canmirror.Online(nonce)}
    assert len(mirror.control) >= onlines, (len(mirror.control), onlines)
    assert mirror.empty == 1, f"{mirror.empty} empty blocks, only the leading delimiter expected"


def test_the_flush_sends_a_full_ring_with_the_transmit_interrupt_off(run):
    console, _ = run
    match = _line(console, r"can flush: accepted (\d+), done (\d+), onlines (\d+), mirror dropped "
                           r"(\d+), drained (\d+), cut (\d+)")
    accepted, done, onlines, dropped, drained, cut = (int(group) for group in match.groups())
    # Every frame done and into the ring, none dropped: it holds them all, with the transmit
    # interrupt off. Then the flush sent all of it, the ONLINEs that TIMER1's passes added
    # meanwhile too, and cut nothing (UART1 is a file here: there is always room). The frames
    # themselves are on UART1, in their order (the test below).
    assert (accepted, done, dropped, cut) == (len(FLUSH), len(FLUSH), 0, 0), match[0]
    assert drained == len(FLUSH) * FRAME_WIRE + onlines * ONLINE_WIRE, match[0]


def test_the_mirror_holds_every_done_frame_and_nothing_else_in_bus_order(run):
    console, mirror = run
    # A tail can only be a repeated ONLINE that the power-off cut short: the frames below are
    # compared whole and in full.
    assert not mirror.bad and mirror.tail_bytes < len(canmirror.encode_online(0))
    done = [handle for pattern in EVENT_LINES
            for handle, kind in _events(_line(console, pattern)[1]) if kind == "D"]
    done += FLUSH
    found = [(message.arbitration_id, message.is_extended_id, message.is_remote_frame,
              message.dlc, bytes(message.data)) for message in mirror.frames]
    # Data byte i of each frame is the handle's low byte plus i (can_selftest.c); a remote frame
    # carries none.
    assert found == [(can_id, ext, rtr, dlc,
                      b"" if rtr else bytes(((handle & 0xFF) + i) & 0xFF for i in range(dlc)))
                     for handle in done for can_id, ext, rtr, dlc in [FRAMES[handle]]]
