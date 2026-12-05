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

THREE THREADS, so that no side waits for another:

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
    room for it).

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

COUNTERS (counters(), and <workdir>/canbridge.json when the bridge closes): frames_out (FRAME_OUT
sent on the bus), bus_tx_failed, frames_in (frames from the bus), frames_in_synced (those that
came after the first SYNC was queued, other than the ones in bus_rx_refused), frames_to_guest
(FRAME_INs written to the guest), transport_overflow, dropped_offline, bus_rx_refused (a frame
from the bus that no FRAME_IN can carry: CAN FD or an error frame, whenever it came),
bus_rx_overflow (frames the bridge's bus socket lost), guest_queue_high_water, onlines, starts
(ONLINEs whose nonce was not the one last answered), syncs (SYNCs written to the guest),
wrong_version, control (ONLINEs and SIM_DONEs, as canmirror counts them), link_bad, empty,
guest_bytes, and max_guest_silence_s, the longest time between two reads of guest bytes. That
one is host time, a harness diagnostic and never a figure of the node (fcn_tools.qemu runs QEMU
without -icount); guest_silences() gives the silences after which the guest resumed.
dropped_offline counts both the frames dropped before the first SYNC and those emptied out of
the queue at a new start. frames_to_guest and syncs count packets written whole: one the writer
had taken from the queue but not written when the connection ended or the bridge closed is in
no counter.

    python -m fcn_tools.canbridge --can udp:29500 --workdir W

prints QEMU's arguments, bridges until SIGINT or SIGTERM and writes the counters, for a manual
run against the M3 (for example flasher --can socketcan:vcan0).
"""
from __future__ import annotations

import argparse
import collections
import json
import select
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import can

from . import bus as bus_module
from . import canmirror, qemu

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

_LOOPBACK = "127.0.0.1"
_RECV_BYTES = 65536

# What the guest queue holds: (kind, wire bytes). Only FRAME_INs count against its bound.
_FRAME = canmirror.FRAME_IN
_SYNC = canmirror.SYNC

_COUNTERS = (
    "frames_out", "bus_tx_failed",
    "frames_in", "frames_in_synced", "frames_to_guest",
    "transport_overflow", "dropped_offline", "bus_rx_refused", "bus_rx_overflow",
    "guest_queue_high_water",
    "onlines", "starts", "syncs", "wrong_version",
    "control", "link_bad", "empty", "guest_bytes",
    "max_guest_silence_s",
)


class BridgeError(RuntimeError):
    """The bridge could not do its work: a thread that failed or did not end, or the bus
    failed. The guest's connection ending, however it ends, is none: QEMU ends when the harness
    powers the board off (guest_end says how)."""


class Bridge:
    """The guest's UART1 on the bus `spec` (fcn_tools.bus.open_bus()), with its files in
    `workdir`. Use it as a context manager, or call close(). See the module's text.

    The bridge listens as soon as it is made; `port` is its TCP port, chardev_args() the QEMU
    arguments that connect UART1 to it. `bus` is its participant on the bus."""

    def __init__(self, spec: str, workdir: str | Path) -> None:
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

        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._uart1 = None
        self.bus: can.BusABC | None = None
        try:
            # Before listen(), so that the connection inherits it from its first byte.
            self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER_BYTES)
            self._listener.bind((_LOOPBACK, 0))
            self._listener.listen(1)
            self.port: int = self._listener.getsockname()[1]
            self._uart1 = open(self.uart1_path, "wb")
            self.bus = bus_module.open_bus(spec)
        except BaseException:
            self._release()
            raise
        self._threads = [
            threading.Thread(target=self._run, args=(body,), name=name, daemon=True)
            for body, name in ((self._guest_reader, "canbridge-guest"),
                               (self._bus_reader, "canbridge-bus"),
                               (self._guest_writer, "canbridge-writer"))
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
        with self._lock:
            self.onlines += 1
            if online.version != canmirror.LINK_VERSION:
                self.wrong_version += 1
                return
            if online.nonce != self._nonce:
                # A new start of the node: what waits in the queue was meant for the old one.
                self.dropped_offline += self._queued_frames
                self._queue.clear()
                self._queued_frames = 0
                self._nonce = online.nonce
                self.starts += 1
            self._queue.append((_SYNC, canmirror.encode_sync(online.nonce)))
            self._lock.notify_all()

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
                else:
                    self.syncs += 1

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

    # --------------------------------------------------------------------------- the end

    def _release(self) -> None:
        for closer in (self._listener.close,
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
    args = parser.parse_args(argv)
    stop = threading.Event()

    def _stop(_signum, _frame):
        stop.set()

    previous = {signum: signal.signal(signum, _stop) for signum in (signal.SIGTERM, signal.SIGINT)}
    try:
        with Bridge(args.can, args.workdir) as bridge:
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
