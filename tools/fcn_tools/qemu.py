# SPDX-License-Identifier: MIT
"""The Cortex-M3 build on QEMU's mps2-an385, run as the target tests run it (tests/target).

One QEMU process is one power-on of the board: the bootloader (fcn_boot_cm3.elf) is loaded by
-kernel into SSRAM1 at 0x0, where QEMU restores it at every reset, so that it is the reset
vector of every start and cannot be written (a write-protected boot sector). The flash is the
16 MiB PSRAM at 0x21000000, backed by a file with share=on: it keeps what the guest writes
across resets, QEMU runs and a SIGKILL. Nothing else is loaded: QEMU would restore a loaded
blob at every reset, so images reach the slots only through the flash file (fcn_flash).

    qemu-system-arm -M mps2-an385,memory-backend=fl
        -object memory-backend-file,id=fl,size=16M,mem-path=<flash>,share=on
        -kernel fcn_boot_cm3.elf -display none -monitor none
        -serial file:<uart0.log> -serial file:<uart1.bin> -qmp unix:<qmp>,server=on,wait=off

It runs without -no-reboot, so a reset (SYSRESETREQ, the watchdog) restarts the bootloader in
the same process, as on a board, and without -icount: with sleep=off SysTick ran at half the
rate of timer 0 when it was tried, and sleep=on is real time anyway. QEMU is therefore not
cycle-accurate and runs as fast as the host lets it: no time measured here is a figure of the
target, and a test asserts what happened, never how long it took.

UART1, the CAN wire, goes to a file by default. It can instead be a TCP client of a listener
on the host (the CAN bridge, fcn_tools.canbridge), with the arguments uart1_socket() makes in
place of the second -serial:

    -chardev socket,id=u1,host=127.0.0.1,port=<port>,server=off,nodelay=on -serial chardev:u1

QEMU is the client so that no byte is lost: it connects while it starts, before the guest runs,
and fails to start if nothing listens, whereas a server (server=on,wait=off) drops what the guest
sends while no client is connected. nodelay=on because QEMU writes one byte at a time.

THE FLASH FILE. fcn_flash and the decoders (fcn_tools.flash) work on the device, 0x202000 bytes
(platform/common/flash_table.h); QEMU accepts only a backend of the PSRAM's size, 16 MiB.
pad_flash() extends a device file with erased bytes before a run, trim_flash() cuts it back
after one, and refuses to if the guest wrote beyond the device (the product never does, so such
a write is a stray store, which the flash being RAM would otherwise hide).

THE END OF A RUN. The product never stops by itself (the bootloader halts in WFI when nothing is
bootable; the node runs until the power goes). A run ends by kill() (SIGKILL: a power-off,
whatever the guest was doing) or over QMP: stop() halts the CPU, memsave() copies guest memory
to a file (the stacks, for the high-water marks), cont() lets it run again, quit() ends QEMU.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from . import flash as flash_format

QEMU = "qemu-system-arm"
MACHINE = "mps2-an385"
#: The device in the file (fcn_flash's size) and the file QEMU needs (the PSRAM's size).
DEVICE_SIZE = flash_format.SIZE
FILE_SIZE = flash_format.QEMU_FILE_SIZE
ERASED = b"\xff"


# ------------------------------------------------------------------------------ the flash file


def pad_flash(path: str | Path) -> None:
    """Make the device file `path` QEMU's 16 MiB file: erased bytes after the device. A file
    that is 16 MiB already is left as it is; any other size raises ValueError."""
    path = Path(path)
    size = path.stat().st_size
    if size == FILE_SIZE:
        return
    if size != DEVICE_SIZE:
        raise ValueError(f"{path}: {size} bytes; a flash file has {DEVICE_SIZE} (the device) or "
                         f"{FILE_SIZE} (QEMU's)")
    with path.open("ab") as file:
        file.write(ERASED * (FILE_SIZE - DEVICE_SIZE))


def trim_flash(path: str | Path) -> None:
    """Cut QEMU's 16 MiB file `path` back to the device, for fcn_flash. A file of the device's
    size is left as it is. ValueError, the file unchanged, if a byte beyond the device is not
    erased (the guest stored outside the flash device) or the size is neither."""
    path = Path(path)
    size = path.stat().st_size
    if size == DEVICE_SIZE:
        return
    if size != FILE_SIZE:
        raise ValueError(f"{path}: {size} bytes; a flash file has {DEVICE_SIZE} (the device) or "
                         f"{FILE_SIZE} (QEMU's)")
    with path.open("rb") as file:
        file.seek(DEVICE_SIZE)
        tail = file.read()
    stray = tail.lstrip(ERASED)
    if stray:
        at = DEVICE_SIZE + len(tail) - len(stray)
        raise ValueError(f"{path}: byte 0x{at:06x} (CPU 0x{0x21000000 + at:08x}) beyond the "
                         f"flash device is not erased: a store outside the device")
    os.truncate(path, DEVICE_SIZE)


# ------------------------------------------------------------------------------ the command


def uart1_socket(port: int, host: str = "127.0.0.1") -> list[str]:
    """QEMU's arguments that make UART1 a TCP client of `host`:`port` (see the module's text)."""
    return ["-chardev", f"socket,id=u1,host={host},port={port},server=off,nodelay=on",
            "-serial", "chardev:u1"]


def command(boot_elf: str | Path, flash_file: str | Path, uart0: str | Path,
            uart1: str | Path | Sequence[str], qmp: str | Path, qemu: str = QEMU) -> list[str]:
    """QEMU's command line for one power-on of the board (see the module's text). `uart1` is
    the file UART1 writes to, or the arguments that connect it elsewhere (uart1_socket())."""
    if isinstance(uart1, (str, os.PathLike)):
        uart1_args = ["-serial", f"file:{uart1}"]
    else:
        uart1_args = list(uart1)
        if uart1_args.count("-serial") != 1:  # none would leave UART1 unconnected; two, UART2
            raise ValueError(f"UART1's arguments need exactly one -serial: {uart1_args}")
    return [
        qemu, "-M", f"{MACHINE},memory-backend=fl",
        "-object", f"memory-backend-file,id=fl,size=16M,mem-path={flash_file},share=on",
        "-kernel", str(boot_elf), "-display", "none", "-monitor", "none",
        # The order of the -serial arguments is the order of the UARTs: UART0 first.
        "-serial", f"file:{uart0}", *uart1_args,
        "-qmp", f"unix:{qmp},server=on,wait=off",
    ]


def available(qemu: str = QEMU) -> bool:
    """Whether `qemu` can be found on PATH."""
    return shutil.which(qemu) is not None


# --------------------------------------------------------------------------------------- QMP


class QmpError(RuntimeError):
    """QMP could not be reached, or a command failed."""


class Qmp:
    """A QMP connection: the greeting read and capabilities negotiated on connect()."""

    def __init__(self, path: str | Path, timeout: float = 10.0):
        self.path = str(path)
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._stream: Any = None

    def connect(self) -> "Qmp":
        """Connect, retrying while QEMU has not yet made the socket (until the timeout)."""
        deadline = time.monotonic() + self.timeout
        while True:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect(self.path)
                break
            except OSError as error:
                sock.close()
                if time.monotonic() >= deadline:
                    raise QmpError(f"cannot connect to QMP at {self.path}: {error}") from error
                time.sleep(0.05)
        self._sock = sock
        self._stream = sock.makefile("rw", encoding="utf-8", newline="\n")
        greeting = self._read()
        if "QMP" not in greeting:
            raise QmpError(f"no QMP greeting: {greeting}")
        self.execute("qmp_capabilities")
        return self

    def _read(self) -> dict:
        line = self._stream.readline()
        if not line:
            raise QmpError("QMP closed the connection")
        return json.loads(line)

    def execute(self, name: str, **arguments: Any) -> Any:
        """Run the command `name`; its "return", or QmpError with QMP's "error"."""
        if self._stream is None:
            raise QmpError("not connected")
        message: dict[str, Any] = {"execute": name}
        if arguments:
            message["arguments"] = arguments
        self._stream.write(json.dumps(message) + "\n")
        self._stream.flush()
        while True:  # asynchronous events (STOP, RESET, ...) come before the reply
            reply = self._read()
            if "return" in reply:
                return reply["return"]
            if "error" in reply:
                raise QmpError(f"{name}: {reply['error']}")

    def close(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except OSError:
                pass
        if self._sock is not None:
            self._sock.close()
        self._stream = self._sock = None

    def __enter__(self) -> "Qmp":
        return self.connect()

    def __exit__(self, *_: object) -> None:
        self.close()


# --------------------------------------------------------------------------------- the board


@dataclass
class RunResult:
    """How a run() ended: "matched" (the pattern appeared), "timeout" (it did not in time) or
    "exited" (QEMU ended by itself); the UART0 text; QEMU's exit status (None if it was killed,
    which is the normal end)."""
    ended: str
    uart0: str
    returncode: int | None
    match: re.Match | None = None


class Board:
    """One power-on of the board in `workdir`: QEMU running fcn_boot_cm3 over `flash_file`.

    The flash file is padded to 16 MiB by start() and trimmed back by kill()/quit() (and by the
    context manager's exit). UART0 (the console) goes to <workdir>/uart0.log, UART1 to
    uart1.bin, QEMU's own output to qemu.log; each run starts them empty. With `uart1`, QEMU's
    arguments for UART1 (uart1_socket()), UART1 goes there instead, and the board neither
    writes nor empties uart1.bin: whoever is at the other end owns it (the CAN bridge keeps its
    copy of the stream there)."""

    def __init__(self, boot_elf: str | Path, flash_file: str | Path, workdir: str | Path,
                 qemu: str = QEMU, uart1: Sequence[str] | None = None):
        self.boot_elf = Path(boot_elf)
        self.flash_file = Path(flash_file)
        self.workdir = Path(workdir)
        self.qemu = qemu
        self.uart1 = list(uart1) if uart1 is not None else None
        self.uart0_path = self.workdir / "uart0.log"
        self.uart1_path = self.workdir / "uart1.bin"
        self.log_path = self.workdir / "qemu.log"
        # AF_UNIX paths are limited to about 107 bytes; pytest's tmp_path can be longer.
        self.qmp_path = Path(f"/tmp/fcn-qmp-{os.getpid()}-{id(self):x}")
        self.proc: subprocess.Popen | None = None

    def command(self) -> list[str]:
        uart1 = self.uart1 if self.uart1 is not None else self.uart1_path
        return command(self.boot_elf, self.flash_file, self.uart0_path, uart1, self.qmp_path,
                       self.qemu)

    def start(self) -> "Board":
        if self.proc is not None:
            raise RuntimeError("the board is running already")
        self.workdir.mkdir(parents=True, exist_ok=True)
        pad_flash(self.flash_file)
        self.uart0_path.write_bytes(b"")
        if self.uart1 is None:
            self.uart1_path.write_bytes(b"")
        self.qmp_path.unlink(missing_ok=True)
        with self.log_path.open("w") as log:
            log.write("$ " + " ".join(self.command()) + "\n")
            log.flush()
            self.proc = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
        return self

    def uart0(self) -> str:
        """The console so far."""
        try:
            return self.uart0_path.read_bytes().decode("utf-8", "replace")
        except FileNotFoundError:
            return ""

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def wait_for(self, pattern: str, timeout: float, count: int = 1) -> RunResult:
        """Wait until the console holds `count` matches of the regular expression `pattern`
        (multiline), QEMU ends, or `timeout` seconds pass. The board keeps running."""
        regex = re.compile(pattern, re.MULTILINE)
        deadline = time.monotonic() + timeout
        while True:
            text = self.uart0()
            matches = list(regex.finditer(text))
            if len(matches) >= count:
                return RunResult("matched", text, None, matches[count - 1])
            if not self.running():
                code = self.proc.returncode if self.proc is not None else None
                return RunResult("exited", self.uart0(), code)
            if time.monotonic() >= deadline:
                return RunResult("timeout", text, None)
            time.sleep(0.05)

    def qmp(self) -> Qmp:
        """A QMP connection to the running board (a context manager)."""
        return Qmp(self.qmp_path)

    def stop(self) -> None:
        """Halt the CPU (QMP stop); the memory stays as it is."""
        with self.qmp() as q:
            q.execute("stop")

    def cont(self) -> None:
        """Let the CPU run again after stop() (QMP cont), from where it halted."""
        with self.qmp() as q:
            q.execute("cont")

    def memsave(self, addr: int, size: int, path: str | Path) -> bytes:
        """Copy `size` bytes of guest memory at virtual address `addr` into `path` (QMP memsave)
        and return them. Stop the CPU first for a consistent copy."""
        with self.qmp() as q:
            q.execute("memsave", val=addr, size=size, filename=str(Path(path).resolve()))
        return Path(path).read_bytes()

    def quit(self, timeout: float = 10.0) -> int | None:
        """End QEMU over QMP (quit), then trim the flash file. Kills it if it does not end."""
        if self.running():
            try:
                with self.qmp() as q:
                    q.execute("quit")
            except (QmpError, OSError, ValueError):
                pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return self.kill()
        return self._ended()

    def kill(self) -> int | None:
        """A power-off: SIGKILL QEMU, whatever the guest is doing, then trim the flash file."""
        if self.running():
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait()
        return self._ended()

    def _ended(self) -> int | None:
        code = self.proc.returncode if self.proc is not None else None
        self.proc = None
        self.qmp_path.unlink(missing_ok=True)
        if self.flash_file.exists():
            trim_flash(self.flash_file)
        return code

    def __enter__(self) -> "Board":
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.kill()


def run(boot_elf: str | Path, flash_file: str | Path, workdir: str | Path, timeout: float,
        until: str | None = None, count: int = 1, qemu: str = QEMU) -> RunResult:
    """One power-on: start the board, wait until the console holds `count` matches of `until`
    (or, without `until`, for `timeout` seconds), then power it off (kill). The result's
    returncode is QEMU's status if it ended by itself, None if it was killed."""
    board = Board(boot_elf, flash_file, workdir, qemu)
    board.start()
    try:
        result = board.wait_for(until if until is not None else r"(?!x)x", timeout, count)
    finally:
        code = board.kill()
    if until is None and result.ended == "timeout":
        result = RunResult("timeout", board.uart0(), None)
    result.uart0 = board.uart0()
    if result.ended == "exited":
        result.returncode = code
    return result
