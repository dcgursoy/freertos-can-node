# SPDX-License-Identifier: MIT
"""The bridge between the Cortex-M3 node's UART1 and the project's CAN bus.

QEMU's mps2-an385 has no CAN controller, so the node on the M3 reaches the bus through its
UART1, which carries the link's packets in both directions (platform/cm3/cm3_link.h, and
fcn_tools.canmirror for the host's side of the codec). The bridge joins the bus as one more
participant, exactly as a node or a tester does (fcn_tools.bus.open_bus(): one slot of a UDP
bus, which it sends from, or a SocketCAN interface), and connects that participant to the
guest's UART1:

    with Bridge("udp:29500", workdir) as bridge:
        qemu.Board(..., uart1=bridge.chardev_args())   # QEMU connects as it starts

THE CONNECTION. The bridge listens on a TCP port of the loopback interface (an ephemeral one,
outside the blocks of fcn_tools.ports) before QEMU starts; QEMU is the client
(chardev_args(), which are fcn_tools.qemu.uart1_socket()'s arguments for the bridge's port, so
that the two cannot disagree), connects before the guest runs, and fails to start if nobody
listens. The bridge takes exactly one connection and then closes its listening socket. TCP,
not a Unix socket: QEMU writes UART bytes one at a time, and a Unix socket takes only a few
hundred of those before the writer has to wait, where TCP loopback takes megabytes, so that a
reader of the bridge that pauses costs the guest no transmitted frame.

FOUR THREADS, so that no side waits for another:

  - the guest reader appends every byte the guest writes to <workdir>/uart1.bin (the file the
    harness kept without a bridge: canmirror.read_file() and the target tests read it as
    before) and decodes the stream (canmirror.StreamDecoder): a FRAME_OUT is sent on the bus,
    an ONLINE answered (below); ONLINE and SIM_DONE are counted as control, as canmirror counts
    them; a block that is no packet of the guest's direction is counted in link_bad. When the
    bridge closes, the reader first takes what the guest wrote and the bridge has not read yet
    (the harness kills QEMU, then closes the bridge: the guest's last bytes still belong in
    uart1.bin and on the bus);
  - the bus reader turns every frame from the bus into a FRAME_IN for the guest queue, a FIFO
    bounded at GUEST_QUEUE_FRAMES frames; a frame that finds it full is dropped and counted in
    transport_overflow, as a node's socket that overflows drops a frame. It never waits for
    the guest, so the bridge's own bus socket does not overflow while the guest is slow;
  - the guest writer takes the queue's packets, FRAME_INs and SYNCs alike, in their order and
    writes each one whole: a SYNC is never written into the middle of a FRAME_IN. It waits
    while the guest does not read (QEMU takes a received byte only when the guest's UART has
    room for it);
  - the sim thread serves the sim port, if there is one (SIMULATION CONTROL below), and
    answers with an error every SIM the guest has not answered within SIM_ANSWER_S, with or
    without a sim port: the held fault and the armed commands are SIMs too.

THE EPOCH (the node's side is cm3_link.h's gate). The guest's UART1 connection survives a
reset of the board, so bytes the bridge wrote for one start of the node would reach the next.
The node therefore starts closed: it sends ONLINE with a nonce that names its start, repeats it
until it is answered, and discards everything it receives before SYNC with that nonce. The
bridge answers ONLINE keyed on the nonce:

  - the FIRST ONLINE with a nonce other than the one last answered (a new start of the node)
    empties the guest queue, whose frames were meant for the old start (counted in
    dropped_offline), and then queues SYNC(nonce) behind it;
  - a REPEATED ONLINE with the nonce last answered queues SYNC(nonce) only. A repeat is
    expected whenever the first SYNC still waits behind a backlog in the socket buffers: the
    guest reads that backlog at the link's rate before it sees the SYNC. Emptying the queue
    again would drop frames that are already live for the guest.

"Last answered" is one nonce, not every nonce seen: the nonces A, B, A are three starts. The
SYNC goes to the tail of the FIFO, so every stale frame still queued would reach the guest
before it and be discarded by the gate; emptying the queue saves the link that time.

Before the first SYNC no frame is queued: frames from the bus are dropped and counted in
dropped_offline. An ONLINE of another link version is not answered (wrong_version).

HOW MUCH CAN WAIT FOR THE GUEST. While the guest does not read, the writer writes until the
kernel no longer reports the connection writable, then waits; the bus reader goes on filling
the queue, and once it holds GUEST_QUEUE_FRAMES the frame that arrives is dropped. How much the
kernel takes before the writer waits, and how much more it takes later (its timers open the
window again, so frames sent after an overflow can still reach the guest), depends on the host
and on QEMU's receive buffer, on top of the SEND_BUFFER_BYTES the bridge's socket asks for. A
writer that sent until the kernel refused got 33 to 80 KB in (1,650 to 4,000 FRAME_INs,
measured on Linux 6.6 against QEMU and against a plain socket); the bridge's writer, which
waits for select(), stops earlier. None of these amounts is a figure of anything. What keeps
them that small is the send buffer: the bridge's socket asks for SEND_BUFFER_BYTES, and the
kernel holds no more than that and the guest's receive buffer; without it, the kernel's
autotuning let a writer that never waited get 2.7 MB in. The bound on stale frames across a
reset is still the epoch, not a buffer size: whatever the bridge wrote before the SYNC, the
node's gate discards.

The bridge adds no timing, no arbitration and no acknowledgement: the guest's controller model
does those, as a host node's does. Frames of one sender keep their order (one bus reader, one
FIFO, one writer).

SIMULATION CONTROL. With a sim port (Bridge(..., sim_port=N), --sim-port N) the bridge serves
the protocol of the host node's simulation control channel (platform/posix/posix_sim.h: one
"<token> <command> [arguments]" per UDP datagram on 127.0.0.1, answered "<token> ok key=value
..." or "<token> err <message>"), so that fcn_tools.simctl.SimControl drives the node on the M3
as it drives a host node:

  - ping: pid=<the bridge's process id> while the guest is synced; err offline otherwise;
  - can.status: the guest's controller, read with a SIM (op status) and answered from its
    SIM_DONE, under the host's keys (posix_can.c): state tec rec fault tx tx_failed tx_aborted
    rx rx_errors rx_lost_fault wire_overruns bus_off late_resyncs rx_fifo_overruns, then the
    bridge's transport_tx (frames_out), transport_rx (frames_in less bus_rx_refused: as on the
    host, a frame is counted in one of transport_rx and transport_malformed, never both),
    transport_malformed (frames or datagrams from the bus that reached the bridge and that no
    FRAME_IN carries: bus_rx_refused, and on the UDP bus the datagrams it dropped as no frame
    of the bus) and
    transport_overflow (frames from the bus lost on their way to the guest: transport_overflow
    and bus_rx_overflow), then the guest's own link_bad and rx_before_sync. The host's keys of
    its pacing, its lags, its tick and its own transport's failures are not there: a node on
    the M3 has none of them (and its link_bad is the guest's, not the bridge's counter of that
    name). The counters are the guest's u32 ones;
  - can.fault none|short|dominant|noack: a fault of the bus, so the bridge HOLDS it (fault): it
    forwards it to a synced guest and answers from the SIM_DONE (fault=<name> applied=now), or
    answers at once (applied=at_sync) while the guest is not synced; and it applies the held
    fault, if it is not none, after the SYNC of every new start, as a fault of a real bus
    outlasts a reset of one of its nodes. A host node's fault is the node's and ends with its
    run, the one difference between the two;
  - can.inject tx|rx <count>: forwarded once (fcn_tools.simctl never repeats it), answered
    tx_errors=<count> or rx_errors=<count>; err offline while the guest is not synced. The
    arguments are exactly those two words, a count from 1 to 2^32 - 1 in decimal (the host
    node's sscanf() also lets words follow, and a sign);
  - can.trace: err not on the target; anything else: the host node's errors.

A command the guest has to carry out goes to it as a SIM packet through the same FIFO as the
frames, behind what is queued already, and its request is answered when the SIM_DONE with the
packet's id comes back; a guest that refuses it (ok 0) makes the answer an error. Requests do
not wait for each other. One that gets no SIM_DONE within SIM_ANSWER_S is answered with an
error and the id freed (sim_expired). A new start answers every request still waiting with an
error, a can.fault with ok ... applied=at_sync (the new start gets the held fault): the old
start can no longer answer it (its SIM_DONE would have come before the new ONLINE), and the new
one never takes a SIM written before its SYNC.

ARMED COMMANDS. arm_on_sync(start, commands) gives commands for the guest (can.status,
can.fault, can.inject, as on the sim port) to send right behind the SYNC of a start of the
node, so that they apply before the guest takes any frame of that start: a stimulus that must
hit the start's first frames. Starts are numbered as `starts` counts them, from 1 (the first
ONLINE the bridge answers). The first ONLINE of a start thus queues, in this order: the SYNC,
the held fault, then the start's armed commands, each once; a repeated ONLINE of the start
queues a SYNC only. at_sync() lists what was sent at each start and what the guest answered.

COUNTERS (counters(), and <workdir>/canbridge.json when the bridge closes): frames_out (FRAME_OUT
sent on the bus), bus_tx_failed, frames_in (frames from the bus), frames_in_synced (those that
came after the first SYNC was queued, other than the ones in bus_rx_refused), frames_to_guest
(FRAME_INs written to the guest), transport_overflow, dropped_offline, bus_rx_refused (a frame
from the bus that no FRAME_IN can carry: CAN FD or an error frame, whenever it came),
bus_rx_overflow (frames the bridge's bus socket lost), guest_queue_high_water, onlines, starts
(ONLINEs whose nonce was not the one last answered), syncs (SYNCs written to the guest),
wrong_version, control (ONLINEs and SIM_DONEs, as canmirror counts them), link_bad, empty,
guest_bytes, sim_requests (datagrams the sim port took), sims (SIM packets written to the
guest), sim_done (SIM_DONEs that answered a SIM), sim_unmatched (SIM_DONEs that answered none),
sim_expired, held_faults (held faults queued at a start), armed (armed commands queued at a
start), and max_guest_silence_s, the longest time between two reads of guest bytes. That
one is host time, a harness diagnostic and never a figure of the node (fcn_tools.qemu runs QEMU
without -icount); guest_silences() gives the silences after which the guest resumed.
dropped_offline counts both the frames dropped before the first SYNC and those emptied out of
the queue at a new start. frames_to_guest and syncs count packets written whole: one the writer
had taken from the queue but not written when the connection ended or the bridge closed is in
no counter.

    python -m fcn_tools.canbridge --can udp:29500 --workdir W [--sim-port N]

prints QEMU's arguments, bridges until SIGINT or SIGTERM and writes the counters, for a manual
run against the M3 (for example flasher --can socketcan:vcan0).
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import select
import signal
import socket
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import can

from . import bus as bus_module
from . import canmirror, qemu
from .udpbus import SLOTS as UDP_SLOTS
from .udpbus import UdpBus

#: Frames the guest queue holds; one more is dropped and counted in transport_overflow.
GUEST_QUEUE_FRAMES = 512
#: The send buffer the bridge's socket asks for (the kernel doubles it). It bounds what the
#: bridge's side of the connection holds; QEMU's receive buffer comes on top (module text).
#: Without it the kernel's autotuning lets megabytes of stale frames wait for the guest.
SEND_BUFFER_BYTES = 16 * 1024
#: A pause between two reads of guest bytes at least this long is kept for guest_silences().
SILENCE_RECORD_S = 0.1
#: How often a waiting thread looks whether the bridge is closing; it bounds close(), nothing
#: else.
POLL_S = 0.05
#: How long close() waits for a thread to end before it reports the bridge as hung.
JOIN_TIMEOUT_S = 5.0
#: The longest the guest reader goes on reading once the bridge closes (_drain()): the bound
#: for a guest that is still writing, below JOIN_TIMEOUT_S. A guest that has ended needs only
#: the time to take its backlog, which a reader that kept up leaves small (20,000 FRAME_OUTs
#: written at once, each sent to every slot of the bus, took 1.4 s on the development host).
DRAIN_S = 3.0
#: Names of the files in the work directory.
UART1_FILE = "uart1.bin"
COUNTERS_FILE = "canbridge.json"
#: The longest datagram of the sim port and the longest token of a request, as the host node's
#: (POSIX_SIM_MAX_DATAGRAM, POSIX_SIM_MAX_TOKEN in platform/posix/posix_sim.h): a request is cut
#: to one byte less, and a longer token makes the request malformed.
SIM_MAX_DATAGRAM = 1024
SIM_MAX_TOKEN = 31
#: How long a command waits for the guest's SIM_DONE before it is answered with an error and its
#: id is freed: the bound for a guest that has stopped, not a measurement. It is far above what
#: a SIM waits behind the frames queued before it in the target tests (a few dozen).
SIM_ANSWER_S = 10.0
#: The bus faults of can.fault, in the order can_bus_fault_t (lib/can/can_ctrl.h) numbers them
#: in a SIM and a SIM_DONE.
FAULTS = ("none", "short", "dominant", "noack")
#: The error states, in the order can_fc_state_t numbers them in a SIM_DONE.
STATES = ("active", "passive", "busoff")

_LOOPBACK = "127.0.0.1"
_RECV_BYTES = 65536

# What the guest queue holds: (kind, wire bytes). Only FRAME_INs count against its bound.
_FRAME = canmirror.FRAME_IN
_SYNC = canmirror.SYNC
_SIM = canmirror.SIM

# The SIM ids, a byte: one in use waits for its SIM_DONE.
_SIM_IDS = 256

_COUNTERS = (
    "frames_out", "bus_tx_failed",
    "frames_in", "frames_in_synced", "frames_to_guest",
    "transport_overflow", "dropped_offline", "bus_rx_refused", "bus_rx_overflow",
    "guest_queue_high_water",
    "onlines", "starts", "syncs", "wrong_version",
    "control", "link_bad", "empty", "guest_bytes",
    "sim_requests", "sims", "sim_done", "sim_unmatched", "sim_expired", "held_faults", "armed",
    "max_guest_silence_s",
)


class BridgeError(RuntimeError):
    """The bridge could not do its work: a thread that failed or did not end, or the bus
    failed. The guest's connection ending, however it ends, is none: QEMU ends when the harness
    powers the board off (guest_end says how)."""


@dataclass
class AtSync:
    """A command the bridge sent the guest right behind the SYNC of start `start`: the held
    bus fault (`held`) or a command armed with arm_on_sync(). `reply` is the answer's key=value
    pairs once the guest has carried it out, `error` why it was not; both are None while it
    waits for the guest."""
    start: int
    command: str
    held: bool
    reply: dict[str, str] | None = None
    error: str | None = None


class _Refused(ValueError):
    """A command the bridge does not carry out; the text is the err answer's message."""


@dataclass
class _Request:
    """A SIM waiting for its SIM_DONE: from the sim port (`token` and `address`, where the
    answer goes) or the bridge's own at a SYNC (`record`)."""
    op: int
    arg: int
    deadline: float
    token: str = ""
    address: tuple[str, int] | None = None
    record: AtSync | None = None


def _split_word(text: str) -> tuple[str, str]:
    """`text` cut at its first space, the rest without the spaces that lead it: the node's
    split_word() (posix_sim.c), so that a request is read as the host node reads it."""
    word, _, rest = text.partition(" ")
    return word, rest.lstrip(" ")


def _sim_op(command: str, args: str) -> tuple[int, int]:
    """The SIM (op, arg) that carries out `command` with `args` in the guest, or _Refused with
    the host node's error message (posix_can.c) for a command it does not know or bad args."""
    if command == "can.status":
        return canmirror.SIM_STATUS, 0
    if command == "can.fault":
        if args not in FAULTS:
            raise _Refused(f"unknown fault '{args}' (none, short, dominant, noack)")
        return canmirror.SIM_FAULT, FAULTS.index(args)
    if command == "can.inject":
        words = args.split(" ")
        # ASCII digits only: str.isdigit() also takes the Latin-1 superscripts (a datagram is
        # read as Latin-1), which int() refuses.
        if (len(words) == 2 and words[0] in ("tx", "rx") and words[1].isascii()
                and words[1].isdigit() and 0 < int(words[1]) <= 0xFFFF_FFFF):
            op = canmirror.SIM_INJECT_TX if words[0] == "tx" else canmirror.SIM_INJECT_RX
            return op, int(words[1])
        raise _Refused("usage: can.inject <tx|rx> <count>")
    raise _Refused(f"unknown command '{command}'")


def _check_sim_port(spec: str, sim_port: int) -> None:
    """ValueError unless `sim_port` is 0 (none) or a port of 127.0.0.1 outside the UDP bus of
    `spec`, as the host node checks its --sim-port (node_main.c): a sim socket in a slot of the
    bus would receive every frame sent on it and answer each with an error."""
    if isinstance(sim_port, bool) or not isinstance(sim_port, int) or not 0 <= sim_port <= 65535:
        raise ValueError(f"invalid sim port {sim_port!r} (0 for none, or 1 to 65535)")
    kind, _, argument = spec.partition(":")
    if sim_port and kind == "udp":
        base = int(argument or bus_module.DEFAULT_UDP_PORT)
        if base <= sim_port < base + UDP_SLOTS:
            raise ValueError(f"sim port {sim_port} is one of the ports of the UDP bus {spec} "
                             f"({base} to {base + UDP_SLOTS - 1})")


def _name(names: tuple[str, ...], number: int) -> str:
    return names[number] if number < len(names) else "?"


def _pairs(text: str) -> dict[str, str]:
    return dict(word.split("=", 1) for word in text.split(" ") if "=" in word)


class Bridge:
    """The guest's UART1 on the bus `spec` (fcn_tools.bus.open_bus()), with its files in
    `workdir`. Use it as a context manager, or call close(). See the module's text.

    The bridge listens as soon as it is made; `port` is its TCP port, chardev_args() the QEMU
    arguments that connect UART1 to it. `bus` is its participant on the bus. A `sim_port` other
    than 0 serves simulation control on 127.0.0.1:`sim_port` (ValueError for a port out of
    range or in a slot of the UDP bus); `fault` is the bus fault held from the start (FAULTS),
    applied after the guest's first SYNC."""

    def __init__(self, spec: str, workdir: str | Path, sim_port: int = 0,
                 fault: str = "none") -> None:
        if fault not in FAULTS:
            raise ValueError(f"unknown fault '{fault}' ({', '.join(FAULTS)})")
        _check_sim_port(spec, sim_port)
        self.spec = spec
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.uart1_path = self.workdir / UART1_FILE
        self.counters_path = self.workdir / COUNTERS_FILE

        for name in _COUNTERS:
            setattr(self, name, 0)
        self.max_guest_silence_s = 0.0
        #: How the guest's connection ended: "" while it lasts (or never came), "closed" when
        #: QEMU closed it, "reset: ..." when it was reset (a QEMU killed with unread bytes).
        self.guest_end = ""

        self._stop = threading.Event()
        self._connected = threading.Event()
        self._guest_closed = threading.Event()
        self._errors: list[str] = []
        self._lock = threading.Condition()
        self._queue: collections.deque[tuple[int, bytes]] = collections.deque()
        self._queued_frames = 0
        self._nonce: int | None = None      # the nonce last answered; None: never synced
        self._decoder = canmirror.StreamDecoder(canmirror.NODE_TO_HOST)
        self._last_read: float | None = None
        self._silences: list[tuple[float, float]] = []
        self._guest: socket.socket | None = None
        self._closed = False
        self._fault = fault
        self._armed: dict[int, list[str]] = {}
        self._at_sync: list[AtSync] = []
        self._pending: dict[int, _Request] = {}
        self._next_id = 0

        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._uart1 = None
        self._sim: socket.socket | None = None
        self.sim_port = sim_port
        self.bus: can.BusABC | None = None
        try:
            # Before listen(), so that the connection inherits it from its first byte.
            self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER_BYTES)
            self._listener.bind((_LOOPBACK, 0))
            self._listener.listen(1)
            self.port: int = self._listener.getsockname()[1]
            if sim_port:
                # Loopback only, as the host node's: this socket breaks the bus on purpose.
                self._sim = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._sim.bind((_LOOPBACK, sim_port))
            self._uart1 = open(self.uart1_path, "wb")
            self.bus = bus_module.open_bus(spec)
        except BaseException:
            self._release()
            raise
        self._threads = [
            threading.Thread(target=self._run, args=(body,), name=name, daemon=True)
            for body, name in ((self._guest_reader, "canbridge-guest"),
                               (self._bus_reader, "canbridge-bus"),
                               (self._guest_writer, "canbridge-writer"),
                               (self._sim_server, "canbridge-sim"))
        ]
        for thread in self._threads:
            thread.start()

    # ------------------------------------------------------------------------- interface

    def chardev_args(self) -> list[str]:
        """QEMU's arguments that make UART1 a TCP client of this bridge, for Board(uart1=...)
        or command(): qemu.uart1_socket() for the bridge's address, the one place that knows
        how QEMU is told."""
        return qemu.uart1_socket(self.port, _LOOPBACK)

    @property
    def connected(self) -> bool:
        """True once the guest (QEMU) has connected."""
        return self._connected.is_set()

    def wait_connected(self, timeout: float) -> bool:
        """Wait until the guest has connected; False if `timeout` ran out first."""
        return self._connected.wait(timeout)

    @property
    def synced(self) -> bool:
        """True once a SYNC has been queued for the guest: frames from the bus are forwarded."""
        with self._lock:
            return self._nonce is not None

    @property
    def nonce(self) -> int | None:
        """The nonce of the last ONLINE answered, None before the first."""
        with self._lock:
            return self._nonce

    def queued_frames(self) -> int:
        """FRAME_INs in the guest queue now."""
        with self._lock:
            return self._queued_frames

    def counters(self) -> dict[str, int | float]:
        """Every counter (module text), bus_rx_overflow read now."""
        self._update_bus_rx_overflow()
        with self._lock:
            return {name: getattr(self, name) for name in _COUNTERS}

    @property
    def fault(self) -> str:
        """The bus fault the bridge holds (FAULTS): the last one set by can.fault, by an armed
        can.fault or by the constructor."""
        with self._lock:
            return self._fault

    def arm_on_sync(self, start: int, commands: Iterable[str]) -> None:
        """Send `commands` (can.status, can.fault or can.inject, written as on the sim port) to
        the guest right behind the SYNC of start number `start` (1: the first ONLINE the bridge
        answers), after the held fault, in their order, once. Commands armed for the same
        start before come first. ValueError for a start that has come already or a command
        that is not one of those three, with arguments the sim port would take; nothing is
        armed then."""
        commands = list(commands)
        if isinstance(start, bool) or not isinstance(start, int) or start < 1:
            raise ValueError(f"a start is numbered from 1, not {start!r}")
        for command in commands:
            try:
                _sim_op(*_split_word(command))
            except _Refused as refused:
                raise ValueError(f"cannot arm '{command}': {refused}") from None
        with self._lock:
            if start <= self.starts:
                raise ValueError(f"start {start} has come already ({self.starts} so far)")
            self._armed.setdefault(start, []).extend(commands)

    def at_sync(self) -> list[AtSync]:
        """What the bridge sent behind each SYNC of a start (the held fault, the armed
        commands), in the order sent, with the guest's answers so far: copies."""
        with self._lock:
            return [AtSync(record.start, record.command, record.held,
                           None if record.reply is None else dict(record.reply), record.error)
                    for record in self._at_sync]

    def guest_silences(self, start: float | None = None, end: float | None = None,
                       longer_than: float = 0.3) -> list[tuple[float, float]]:
        """The pauses in the guest's bytes longer than `longer_than` seconds after which the
        guest wrote again, as (begin, end) in time.monotonic(), those that overlap
        [`start`, `end`] when given: a stall that began before a step, or that the guest
        resumed from only after the step had failed, is one of the step's. Host time: a
        harness diagnostic, never a figure of the node. `longer_than` below SILENCE_RECORD_S
        finds only the pauses that long."""
        with self._lock:
            silences = list(self._silences)
        return [(begin, stop) for begin, stop in silences
                if stop - begin > longer_than
                and (start is None or stop > start) and (end is None or begin < end)]

    def close(self) -> dict[str, int | float]:
        """Stop the threads, close the connection, the bus and uart1.bin, write the counters to
        canbridge.json and return them. May be repeated. BridgeError if a thread did not end or
        the bus failed; the files are written and everything closed even then."""
        if self._closed:
            return self.counters()
        self._stop.set()
        with self._lock:
            self._lock.notify_all()
        hung = []
        for thread in self._threads:
            thread.join(JOIN_TIMEOUT_S)
            if thread.is_alive():
                hung.append(thread.name)
        self._update_bus_rx_overflow()
        self._release()
        self._closed = True
        counters = self.counters()
        self.counters_path.write_text(json.dumps(counters, indent=2) + "\n")
        problems = [f"thread {name} did not end" for name in hung] + self._errors
        if problems:
            raise BridgeError("; ".join(problems))
        return counters

    def __enter__(self) -> "Bridge":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def _run(self, body) -> None:
        """A thread's body, whose failure close() reports: a thread that dies quietly would
        stop the forwarding, and a target test would only time out later."""
        try:
            body()
        except Exception as error:  # noqa: BLE001 - reported by close() as a BridgeError
            self._errors.append(f"{threading.current_thread().name}: {error!r}")

    # --------------------------------------------------------------------- the guest side

    def _accept(self) -> socket.socket | None:
        """The guest's connection, or None if the bridge closes before it came."""
        while not self._stop.is_set():
            ready, _, _ = select.select([self._listener], [], [], POLL_S)
            if ready:
                guest, _ = self._listener.accept()
                # One connection only: whoever comes next finds nobody listening.
                self._listener.close()
                guest.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                # Both threads wait in select() and look at _stop in between, so that close()
                # ends them however the guest behaves.
                guest.setblocking(False)
                self._guest = guest
                self._connected.set()
                return guest
        return None

    def _guest_reader(self) -> None:
        guest = self._accept()
        if guest is None:
            return
        while not self._stop.is_set():
            ready, _, _ = select.select([guest], [], [], POLL_S)
            if not ready:
                continue
            try:
                data = guest.recv(_RECV_BYTES)
            except BlockingIOError:
                continue
            except OSError as error:
                # A guest killed with bytes it had not read yet resets the connection: the
                # harness's power-off, not a failure of the bridge.
                self.guest_end = f"reset: {error}"
                break
            if not data:
                self.guest_end = "closed"
                break
            self._take_guest_bytes(data)
        else:
            self._drain(guest)
        self._guest_closed.set()

    def _drain(self, guest: socket.socket) -> None:
        """Take what the guest wrote before the bridge began to close. With -serial file: QEMU
        wrote every byte; a guest killed just before close() has bytes in the socket's receive
        queue, and possibly more in its own send queue, that belong in uart1.bin and on the
        bus all the same. They come up to the connection's end; a guest that is still there
        ends the drain by POLL_S without a byte, one that goes on writing by DRAIN_S."""
        deadline = time.monotonic() + DRAIN_S
        while time.monotonic() < deadline:
            ready, _, _ = select.select([guest], [], [], POLL_S)
            if not ready:
                return
            try:
                data = guest.recv(_RECV_BYTES)
            except BlockingIOError:
                continue
            except OSError as error:
                self.guest_end = f"reset: {error}"
                return
            if not data:
                self.guest_end = "closed"
                return
            self._take_guest_bytes(data)

    def _take_guest_bytes(self, data: bytes) -> None:
        """Everything the guest reader does with the bytes it read: uart1.bin, the counters,
        the decoding and the bus. tests/target/test_bridged_telemetry_cm3.py pauses the reader
        by wrapping this method, so it must stay the reader's one path for all of that."""
        now = time.monotonic()
        self._uart1.write(data)
        self._uart1.flush()
        with self._lock:
            self.guest_bytes += len(data)
            if self._last_read is not None:
                pause = now - self._last_read
                self.max_guest_silence_s = max(self.max_guest_silence_s, pause)
                if pause >= SILENCE_RECORD_S:
                    self._silences.append((self._last_read, now))
            self._last_read = now
        for item in self._decoder.feed(data):
            if isinstance(item, canmirror.BadPacket):
                self.link_bad += 1
            elif item.type == canmirror.FRAME_OUT:
                self._send_on_bus(item.value)
            else:
                # ONLINE and SIM_DONE, as canmirror's mirror counts them, so that canbridge.json
                # and canmirror.read_file(uart1.bin) agree.
                self.control += 1
                if item.type == canmirror.ONLINE:
                    self._on_online(item.value)
                else:
                    self._on_sim_done(item.value)
        self.empty = self._decoder.empty

    def _send_on_bus(self, message: can.Message) -> None:
        try:
            self.bus.send(message)
        except (can.CanError, ValueError):
            # A frame the bus refuses is the bus's business, as on a node: count it, go on.
            self.bus_tx_failed += 1
        else:
            self.frames_out += 1

    def _on_online(self, online: canmirror.Online) -> None:
        """Answer an ONLINE, keyed on its nonce (module text)."""
        answers: list[tuple[_Request, str | None, str]] = []
        with self._lock:
            self.onlines += 1
            if online.version != canmirror.LINK_VERSION:
                self.wrong_version += 1
                return
            if online.nonce == self._nonce:
                # A repeat: the SYNC alone. The fault and the armed commands went with the
                # first, and the queue holds frames that are live for the guest.
                self._queue.append((_SYNC, canmirror.encode_sync(online.nonce)))
                self._lock.notify_all()
                return
            # A new start of the node: what waits in the queue was meant for the old one, and
            # so were the SIMs still waiting for an answer (module text).
            self.dropped_offline += self._queued_frames
            self._queue.clear()
            self._queued_frames = 0
            for sim_id, request in list(self._pending.items()):
                del self._pending[sim_id]
                if request.op == canmirror.SIM_FAULT:
                    answers.append((request, f"fault={self._fault} applied=at_sync", ""))
                else:
                    answers.append((request, None, "the node started again before it answered"))
            self._nonce = online.nonce
            self.starts += 1
            self._queue.append((_SYNC, canmirror.encode_sync(online.nonce)))
            if self._fault != "none":
                self.held_faults += 1
                self._send_at_sync(f"can.fault {self._fault}", held=True)
            for command in self._armed.pop(self.starts, []):
                self.armed += 1
                self._send_at_sync(command, held=False)
            self._lock.notify_all()
        for request, reply, error in answers:
            self._answer(request, reply, error)

    def _send_at_sync(self, command: str, held: bool) -> None:
        """Queue `command` for the start that has just come, recorded in at_sync(). Called with
        the lock held, right behind the start's SYNC."""
        record = AtSync(self.starts, command, held)
        self._at_sync.append(record)
        op, arg = _sim_op(*_split_word(command))       # checked by arm_on_sync()
        if op == canmirror.SIM_FAULT:
            self._fault = FAULTS[arg]                 # an armed fault is held from now on
        if not self._queue_sim(_Request(op, arg, time.monotonic() + SIM_ANSWER_S,
                                        record=record)):
            record.error = f"all {_SIM_IDS} SIM ids wait for an answer"

    def _queue_sim(self, request: _Request) -> bool:
        """Give `request` a free SIM id and queue its SIM behind what the queue holds; False if
        every id waits for an answer. Called with the lock held."""
        for step in range(_SIM_IDS):
            sim_id = (self._next_id + step) % _SIM_IDS
            if sim_id not in self._pending:
                break
        else:
            return False
        self._next_id = (sim_id + 1) % _SIM_IDS
        self._pending[sim_id] = request
        self._queue.append((_SIM, canmirror.encode_sim(sim_id, request.op, request.arg)))
        self._lock.notify_all()
        return True

    def _on_sim_done(self, done: canmirror.SimDone) -> None:
        """Answer the request whose SIM the guest has carried out (module text)."""
        self._update_bus_rx_overflow()       # for can.status's transport_overflow
        with self._lock:
            request = self._pending.pop(done.id, None)
            if request is None:
                self.sim_unmatched += 1
                return
            self.sim_done += 1
            reply, error = None, ""
            if done.op != request.op:
                error = f"the node answered op {done.op} to op {request.op}"
            elif not done.ok:
                error = "the node refused it"
            elif done.op == canmirror.SIM_STATUS:
                reply = self._status_reply(done)
            elif done.op == canmirror.SIM_FAULT:
                reply = f"fault={_name(FAULTS, done.fault)} applied=now"
            elif done.op == canmirror.SIM_INJECT_TX:
                reply = f"tx_errors={request.arg}"
            else:
                reply = f"rx_errors={request.arg}"
        self._answer(request, reply, error)

    def _status_reply(self, done: canmirror.SimDone) -> str:
        """can.status's answer from the guest's SIM_DONE and the bridge's own counters, under
        the host node's keys (module text). Called with the lock held."""
        counts = done.counters
        malformed = self.bus_rx_refused + (self.bus.rx_malformed
                                           if isinstance(self.bus, UdpBus) else 0)
        pairs = (("state", _name(STATES, done.state)), ("tec", done.tec), ("rec", done.rec),
                 ("fault", _name(FAULTS, done.fault)),
                 ("tx", counts["tx_frames"]), ("tx_failed", counts["tx_attempts_failed"]),
                 ("tx_aborted", counts["tx_aborted"]), ("rx", counts["rx_frames"]),
                 ("rx_errors", counts["rx_errors"]), ("rx_lost_fault", counts["rx_lost_fault"]),
                 ("wire_overruns", counts["wire_overruns"]),
                 ("bus_off", counts["bus_off_events"]), ("late_resyncs", counts["late_resyncs"]),
                 ("rx_fifo_overruns", counts["rx_fifo_overruns"]),
                 ("transport_tx", self.frames_out),
                 ("transport_rx", self.frames_in - self.bus_rx_refused),
                 ("transport_malformed", malformed),
                 ("transport_overflow", self.transport_overflow + self.bus_rx_overflow),
                 ("link_bad", counts["link_bad"]), ("rx_before_sync", counts["rx_before_sync"]))
        return " ".join(f"{key}={value}" for key, value in pairs)

    def _answer(self, request: _Request, reply: str | None, error: str) -> None:
        """Give a request its answer: `reply` (key=value pairs) if it was carried out, else
        `error`. To the sim port's client, or into its at_sync() record."""
        if request.record is not None:
            with self._lock:
                if reply is None:
                    request.record.error = error
                else:
                    request.record.reply = _pairs(reply)
        if request.address is not None:
            text = f"ok {reply}" if reply is not None else f"err {error}"
            self._sim_send(f"{request.token} {text}", request.address)

    def _guest_writer(self) -> None:
        if not self._wait_for_connection():
            return
        guest = self._guest
        while True:
            with self._lock:
                while not self._queue and not self._stop.is_set():
                    self._lock.wait(POLL_S)
                if self._stop.is_set():
                    return
                kind, data = self._queue.popleft()
                if kind == _FRAME:
                    self._queued_frames -= 1
            if not self._write_whole(guest, data):
                return
            with self._lock:
                if kind == _FRAME:
                    self.frames_to_guest += 1
                elif kind == _SYNC:
                    self.syncs += 1
                else:
                    self.sims += 1

    def _wait_for_connection(self) -> bool:
        while not self._stop.is_set():
            if self._connected.wait(POLL_S):
                return True
        return False

    def _write_whole(self, guest: socket.socket, data: bytes) -> bool:
        """Write all of `data`, however long the guest takes to read it. False if the bridge
        closes first or the connection is gone."""
        view = memoryview(data)
        while view:
            if self._stop.is_set() or self._guest_closed.is_set():
                return False
            _, ready, _ = select.select([], [guest], [], POLL_S)
            if not ready:
                continue
            try:
                sent = guest.send(view)
            except BlockingIOError:
                continue
            except OSError:
                return False       # the guest is gone; the reader tells how (guest_end)
            view = view[sent:]
        return True

    # ----------------------------------------------------------------------- the bus side

    def _bus_reader(self) -> None:
        while not self._stop.is_set():
            try:
                message = self.bus.recv(POLL_S)
            except can.CanError as error:
                if not self._stop.is_set():
                    self._errors.append(f"reading the bus failed: {error}")
                return
            if message is None:
                continue
            try:
                data = canmirror.encode_frame_in(message)
            except (ValueError, can.CanError):
                with self._lock:
                    self.frames_in += 1
                    self.bus_rx_refused += 1
                continue
            with self._lock:
                self.frames_in += 1
                if self._nonce is None:
                    self.dropped_offline += 1
                    continue
                self.frames_in_synced += 1
                if self._queued_frames >= GUEST_QUEUE_FRAMES:
                    self.transport_overflow += 1
                    continue
                self._queue.append((_FRAME, data))
                self._queued_frames += 1
                self.guest_queue_high_water = max(self.guest_queue_high_water,
                                                  self._queued_frames)
                self._lock.notify_all()

    def _update_bus_rx_overflow(self) -> None:
        if self.bus is None:
            return
        try:
            self.bus_rx_overflow = bus_module.receive_overflow(self.bus)
        except (can.CanError, TypeError):
            pass       # a bus that does not report it: the counter stays as last read

    # --------------------------------------------------------------- simulation control

    def _sim_server(self) -> None:
        """Serve the sim port, if there is one, and expire the SIMs nobody answers (also those
        sent at a SYNC, so this runs without a sim port too)."""
        while not self._stop.is_set():
            self._expire(time.monotonic())
            if self._sim is None:
                self._stop.wait(POLL_S)
                continue
            ready, _, _ = select.select([self._sim], [], [], POLL_S)
            if not ready:
                continue
            try:
                data, address = self._sim.recvfrom(SIM_MAX_DATAGRAM - 1)
            except OSError:
                continue      # an error reported for an earlier answer: the next request
            with self._lock:
                self.sim_requests += 1
            self._serve(data.decode("latin-1").rstrip("\r\n"), address)

    def _serve(self, text: str, address: tuple[str, int]) -> None:
        """Serve one request, as the host node does (posix_sim.c, posix_can.c; module text)."""
        token, rest = _split_word(text)
        command, args = _split_word(rest)
        if not token or not command or len(token) > SIM_MAX_TOKEN:
            self._sim_send("? err malformed request", address)
            return
        try:
            if command == "ping":
                with self._lock:
                    if not self._online():
                        raise _Refused("offline")
                self._sim_send(f"{token} ok pid={os.getpid()}", address)
                return
            if command == "can.trace":
                raise _Refused("not on the target")
            op, arg = _sim_op(command, args)
        except _Refused as refused:
            self._sim_send(f"{token} err {refused}", address)
            return
        with self._lock:
            if op == canmirror.SIM_FAULT:
                self._fault = FAULTS[arg]           # the bus's, whether the guest is there or not
            if not self._online():
                answer = (f"ok fault={self._fault} applied=at_sync" if op == canmirror.SIM_FAULT
                          else "err offline")
            elif self._queue_sim(_Request(op, arg, time.monotonic() + SIM_ANSWER_S, token,
                                          address)):
                return                              # answered at its SIM_DONE
            else:
                answer = f"err all {_SIM_IDS} SIM ids wait for an answer"
        self._sim_send(f"{token} {answer}", address)

    def _online(self) -> bool:
        """True while the guest is synced and connected. Called with the lock held."""
        return self._nonce is not None and not self._guest_closed.is_set()

    def _expire(self, now: float) -> None:
        with self._lock:
            expired = [sim_id for sim_id, request in self._pending.items()
                       if request.deadline <= now]
            requests = [self._pending.pop(sim_id) for sim_id in expired]
            self.sim_expired += len(requests)
        for request in requests:
            self._answer(request, None, f"no answer from the node within {SIM_ANSWER_S} s")

    def _sim_send(self, text: str, address: tuple[str, int]) -> None:
        try:
            self._sim.sendto(text.encode("latin-1"), address)
        except OSError:
            pass      # a client that has gone, or the bridge closing: nobody to tell

    # --------------------------------------------------------------------------- the end

    def _release(self) -> None:
        for closer in (self._listener.close,
                       self._sim.close if self._sim is not None else None,
                       self._guest.close if self._guest is not None else None,
                       self.bus.shutdown if self.bus is not None else None,
                       self._uart1.close if self._uart1 is not None else None):
            if closer is not None:
                try:
                    closer()
                except (OSError, can.CanError):
                    pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--can", default=f"udp:{bus_module.DEFAULT_UDP_PORT}",
                        help="udp[:<base port>] or socketcan:<interface> (default: %(default)s)")
    parser.add_argument("--workdir", type=Path, required=True,
                        help="where uart1.bin and canbridge.json are written")
    parser.add_argument("--sim-port", type=int, default=0,
                        help="serve simulation control on this UDP port of 127.0.0.1 "
                             "(default: none)")
    args = parser.parse_args(argv)
    stop = threading.Event()

    def _stop(_signum, _frame):
        stop.set()

    previous = {signum: signal.signal(signum, _stop) for signum in (signal.SIGTERM, signal.SIGINT)}
    try:
        with Bridge(args.can, args.workdir, sim_port=args.sim_port) as bridge:
            print(" ".join(bridge.chardev_args()), flush=True)
            while not stop.wait(POLL_S):
                pass
    except (OSError, ValueError, can.CanError, BridgeError) as error:
        print(f"fcn_tools.canbridge: {error}", file=sys.stderr)
        return 1
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    print(f"counters: {args.workdir / COUNTERS_FILE}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
