"""Fixtures of the target tests: the Cortex-M3 build on QEMU's mps2-an385 (pytest marker `target`).

The tests need the cm3 build (scripts/test-target.sh builds it: the bootloader fcn_boot_cm3.elf,
the test payloads of tests/cm3/payload, the node linked for each slot (<build>/node) and the
FreeRTOS self-test of tests/cm3), the flash tool of the host's release build and
qemu-system-arm (the link-contract tests only the build). Without them a test is skipped, or
fails when FCN_REQUIRE_TARGET=1 (CI's target job). scripts/test-target.sh runs them after the
unit tests in QEMU; scripts/test-system.sh leaves the marker out.

TargetBoard (the `board` fixture) is one board with one flash file, in the test's work directory
(tests/conftest.py's `workdir`): the flash file is made with the flash tool (factory, stage) or
written raw (factory_state(), for the images the flash tool refuses), and every power_on() is
one QEMU process (fcn_tools.qemu) whose UART0 goes to run<N>/uart0.log (UART1, the node's CAN
mirror, to run<N>/uart1.bin). A run ends with a kill,
a power-off, as soon as the console shows what the test waits for.

A bridged() run is a power-on with UART1 on a CAN bus instead: the test's own UDP bus
(tests/conftest.py's `ports`), through the bridge of fcn_tools.canbridge, which joins the bus as
one participant and keeps its copy of UART1's stream in run<N>/uart1.bin and its counters in
run<N>/canbridge.json. The test does what it needs while the guest runs, inside the with block.

TIMES. QEMU runs without -icount, as fast as the host lets it: a time here is never a figure,
and a test waits for an outcome with a timeout far above what it needs. The one thing host load
can change is a watchdog expiry where none was meant (the bootloader arms 2 s for the image's
start, the payload 500 ms): a reset cause WATCHDOG a test did not expect fails it with a
"host load?" hint, so that it is not mistaken for a bootloader bug. A test of a bridged() run
repeats it once through repeat_on_watchdog() when that start is its only fault, as
test_node_cm3.py repeats node A's run (its module text says why such a start is the host's):
the first start is POWER_ON, every later one is a WATCHDOG start or the next of the starts the
scenario itself causes (`expected_starts`, in their order: an ECUReset, as test_link_cm3.py's
and the update's, gives one REQUESTED start), at least one is a WATCHDOG start, and the
watchdog's FATAL lines are the only ones. power_on() runs are short and not repeated.

A bridged() run that updates the node with the flasher (flasher()) has one more way to fail by
the host: a stall of QEMU or of the bridge longer than a wait of the tester (the node's flow
control within N_Bs, an answer within P2client, a late answer of the trial within the poll's
drain). repeat_on_host_stall() repeats such a run once for a WATCHDOG start, as above (the
update's test names the REQUESTED start of its ECUReset in `expected_starts`, so that a
WATCHDOG start in node B's part of the run is repeated too), or when both of these hold
(FlasherStalled): the failed step's error is one a stall gives (STALL_ERRORS: a timeout, an
unexpected response, a send of can-isotp that failed or did not end), and the bridge saw the
guest's bytes pause for more than GUEST_SILENCE_S and then resume during that step or the one
before it (whose late frames reach the failed one). A wedged node never resumes, so it is not
repeated; nor is a link too slow for a wait with no pause of the guest in it: that is a limit
of the link (the flasher's --slow-link sizes its waits), not the host's load.

ARTIFACTS. The UART logs stay in the work directory; the flash files only when the test fails
(2 MiB each), so that CI's upload holds what a failure needs.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import time
import warnings
from pathlib import Path
from typing import Callable, Iterator, TypeVar

import pytest

from fcn_tools import canbridge, paths, qemu, tester
from fcn_tools import flash as flash_format
from fcn_tools import image as image_format
from fcn_tools.ports import PortBlock

#: The kinds of tests/cm3/payload.
PAYLOAD_KINDS = ("good", "reset", "fault", "hang", "nmihang", "loop")
SLOT_LETTERS = ("a", "b")
#: The fault-injection bootloaders (tests/cm3/CMakeLists.txt), for power_on(boot=...).
FAULT_BOOTS = ("no_select_table", "slot_write")

#: How long a test waits for what it expects in one power-on. No figure (see TIMES): far above
#: what the scenario needs (the longest, payload-nmihang, needs 3 x 2 x 2 s of guest time).
RUN_TIMEOUT_S = 90.0
#: How long a bridged() run waits for QEMU to connect to the bridge, which it does while it
#: starts, before the guest runs. No figure: far above what that takes.
CONNECT_TIMEOUT_S = 30.0
#: The errors of a flasher step (its report's "error") that a stall of the host can cause: the
#: words run_step() writes for udsoncan's timeout and unexpected response, and can-isotp's
#: blocking send that failed (the node's flow control not within N_Bs) or did not end
#: (--slow-link's bound). A negative response, or an answer the sequence cannot use, is none.
STALL_ERRORS = ("timeout", "unexpected response", "BlockingSendFailure", "BlockingSendTimeout")
#: A pause of the guest's bytes at the bridge longer than this, after which the guest wrote
#: again, is a stall of the host (canbridge.Bridge.guest_silences()): host time, never a figure.
#: A running node transmits its heartbeat every 10 ms of guest time (app.c), so a pause that
#: long is no quiet node. Its restart at an ECUReset is a pause too: it counts only together
#: with a failed step whose error a stall gives (STALL_ERRORS), as any pause does.
GUEST_SILENCE_S = 0.3

_CAUSE = re.compile(r"fcn_boot \S+ starting: reset cause (\w+)")

_T = TypeVar("_T")


class UnexpectedWatchdog(pytest.fail.Exception):
    """A test's failure by a start after a WATCHDOG reset that its scenario does not cause (see
    TIMES), with the run's console: the one failure repeat_on_watchdog() may repeat a run for."""

    def __init__(self, message: str, console: str) -> None:
        super().__init__(message, pytrace=False)
        self.console = console


class FlasherStalled(pytest.fail.Exception):
    """A test's failure by a flasher step that a stall of the host failed (see TIMES): the one
    failure besides UnexpectedWatchdog that repeat_on_host_stall() may repeat a run for."""

    def __init__(self, message: str) -> None:
        super().__init__(message, pytrace=False)


@dataclasses.dataclass
class FlasherRun:
    """What TargetBoard.flasher() got from python -m fcn_tools.flasher: its exit status, its
    report (empty without one), what it wrote to stderr, the report's path, and the host's
    time.monotonic() just before it was started and just after it ended."""
    status: int
    report: dict
    stderr: str
    path: Path
    started: float
    ended: float


def _stall_of(flashed: FlasherRun, bridge: canbridge.Bridge) -> list[tuple[float, float]]:
    """The guest's silences that let a stall of the host explain the flasher's failure (TIMES),
    or none: none either for a flasher that did not fail in a step, or failed otherwise.

    The window is the failed step and the step before it. A step's start in the report is
    seconds from the flasher's first request, which comes after `started`: counted from
    `started`, the window begins no later than that step really began, and ends when the flasher
    had ended."""
    steps = flashed.report.get("steps", [])
    failed = flashed.report.get("failed_step")
    at = next((n for n in range(len(steps) - 1, -1, -1)
               if steps[n]["name"] == failed and not steps[n]["ok"]), None)
    if flashed.status != 2 or at is None:
        return []
    error = str(steps[at].get("error", ""))
    if not any(word in error for word in STALL_ERRORS):
        return []
    begin = flashed.started + steps[max(at - 1, 0)]["start_s"]
    return bridge.guest_silences(begin, flashed.ended, GUEST_SILENCE_S)


def _only_an_unexpected_watchdog(console: str, expected_starts: tuple[str, ...] = ()) -> bool:
    """Whether a run that starts once went wrong only by starts after WATCHDOG resets: after
    the first start, POWER_ON, at least one start is a WATCHDOG start and the others are the
    first of `expected_starts`, the reset causes of the starts the scenario causes, in their
    order (a failed run may not have reached them all); nothing but the watchdog's own FATAL
    line reports a failure. With no `expected_starts`, test_node_cm3.py's rule for node A's
    run."""
    starts = _CAUSE.findall(console)
    caused = [cause for cause in starts[1:] if cause != "WATCHDOG"]
    fatal = [line for line in console.splitlines() if "FATAL" in line]
    return (len(starts) >= 2 and starts[0] == "POWER_ON" and "WATCHDOG" in starts[1:]
            and caused == list(expected_starts[:len(caused)])
            and all(line.startswith("FATAL watchdog") for line in fatal))


def _required() -> bool:
    return os.environ.get("FCN_REQUIRE_TARGET", "0") == "1"


def _missing(what: str, hint: str = "build it with scripts/test-target.sh") -> None:
    message = f"{what} ({hint})"
    if _required():
        pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
    pytest.skip(message)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    """Keep each phase's report on the item, so that the board knows whether its test failed."""
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)


@pytest.fixture(scope="session")
def target_build() -> dict[str, Path]:
    """The programs the target tests run; skipped (or failed, FCN_REQUIRE_TARGET=1) without.

    QEMU is not checked here but in `board`: the link-contract tests only read the ELF files.
    """
    found = {"boot": paths.cm3_boot_binary(), "flash_tool": paths.flash_tool_binary()}
    for fault in FAULT_BOOTS:
        found[f"boot_fault_{fault}"] = paths.cm3_fault_boot_binary(fault)
    found["rtos_selftest"] = paths.cm3_rtos_selftest_binary()
    found["can_selftest"] = paths.cm3_can_selftest_binary()
    for kind in PAYLOAD_KINDS:
        for slot in SLOT_LETTERS:
            found[f"{kind}_{slot}"] = paths.cm3_payload(kind, slot)
            found[f"{kind}_{slot}.elf"] = paths.cm3_payload(kind, slot, ".elf")
    for slot in SLOT_LETTERS:
        found[f"node_{slot}"] = paths.cm3_node(slot)
        found[f"node_{slot}.elf"] = paths.cm3_node(slot, ".elf")
    for name, path in found.items():
        if not path.exists():
            _missing(f"{path} not found")
    return found


@pytest.fixture(params=(*PAYLOAD_KINDS, "node"))
def built_kind(request) -> str:
    """Each raw payload target_build holds for both slots: a PAYLOAD_KINDS, then "node". A
    fixture, because a test module cannot import this one by name: `conftest` is whichever
    conftest.py pytest imported last, another directory's when several are given."""
    return request.param


class TargetBoard:
    """One board and its flash file (see the module's text)."""

    def __init__(self, build: dict[str, Path], workdir: Path):
        self.build = build
        self.dir = workdir
        self.flash = workdir / "flash.bin"
        self.runs = 0
        self.images = 0

    # ---------------------------------------------------------------------------- the images

    def payload(self, kind: str, slot: str) -> bytes:
        """The raw payload of `kind` (a PAYLOAD_KINDS, or "node": the node itself) linked for
        `slot` ("a" or "b"): its vector table first."""
        return self.build[f"{kind}_{slot}"].read_bytes()

    @staticmethod
    def pack(raw: bytes, version: str = "1.0.0", target: str = "mps2-an385") -> bytes:
        """`raw` behind lib/image's header for `target`, as the flash tool takes it."""
        return image_format.pack(raw, image_format.parse_version(version),
                                 image_format.TARGETS[target])

    def image(self, kind: str, slot: str, version: str = "1.0.0") -> bytes:
        """The packed payload of `kind` linked for `slot`, for the M3."""
        return self.pack(self.payload(kind, slot), version)

    # ---------------------------------------------------------------------------- the flash

    def tool(self, *args: object) -> subprocess.CompletedProcess:
        """The flash tool on this board's flash file; its result, whatever the status."""
        command = [str(self.build["flash_tool"]), args[0], "--flash-file", str(self.flash),
                   *map(str, args[1:])]
        return subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)

    def image_file(self, data: bytes) -> Path:
        self.images += 1
        path = self.dir / f"image{self.images}.img"
        path.write_bytes(data)
        return path

    def factory(self, image: bytes) -> dict:
        """`fcn_flash factory --target mps2-an385`: a new device with `image` in slot A."""
        done = self.tool("factory", "--no-wait", "--target", "mps2-an385", self.image_file(image))
        assert done.returncode == 0, f"fcn_flash factory: {done.stdout}{done.stderr}"
        return json.loads(done.stdout)

    def stage(self, image: bytes) -> dict:
        """`fcn_flash stage --target mps2-an385`: `image` as the trial in the free slot."""
        done = self.tool("stage", "--no-wait", "--target", "mps2-an385", self.image_file(image))
        assert done.returncode == 0, f"fcn_flash stage: {done.stdout}{done.stderr}"
        return json.loads(done.stdout)

    def factory_state(self, images: dict[int, bytes]) -> None:
        """A device in lib/boot's factory state with raw `images` (slot index: packed image) and
        no record, which the bootloader's first start adopts: how an image the flash tool
        refuses reaches a slot."""
        self.flash.write_bytes(flash_format.factory_state(images))

    def replace_slot(self, slot: int, image: bytes) -> None:
        """Write `image` raw over slot `slot` (index), the rest of the slot erased, leaving the
        metadata as it is: the slot no longer holds the image its record names."""
        offset, size = flash_format.SLOTS[slot]
        data = bytearray(self.flash.read_bytes())
        data[offset:offset + size] = image + b"\xff" * (size - len(image))
        self.flash.write_bytes(bytes(data))

    def name_slot_image_in_record(self, slot: int) -> None:
        """Rewrite the newest metadata record, in place, so that slot `slot` (index) names the id
        of the image the slot now holds (the SHA-256 of its header, as lib/bootimg computes it),
        with the record's CRC and commit field made again: the record a stage of that image
        would have written, had the flash tool not refused it. Its attempt fields stay as they
        are."""
        data = bytearray(self.flash.read_bytes())
        field, body_size, _, stride = flash_format.entry_sizes()
        meta = flash_format.read_metadata(
            bytes(data[flash_format.META_OFFSET:flash_format.META_OFFSET + flash_format.META_SIZE]))
        assert meta.newest is not None, "no record to rewrite"
        offset, _ = flash_format.SLOTS[slot]
        image_id = hashlib.sha256(data[offset:offset + image_format.HEADER_SIZE]).digest()
        slots = list(meta.newest.slots)
        slots[slot] = dataclasses.replace(slots[slot], image_id=image_id)
        record = dataclasses.replace(meta.newest, slots=(slots[0], slots[1]))
        at = (flash_format.META_OFFSET + meta.newest_sector * flash_format.SECTOR_SIZE
              + meta.newest_index * stride)
        # The record and its commit field; the attempt fields after them are kept.
        data[at:at + body_size + field] = flash_format.encode_entry(record)[:body_size + field]
        self.flash.write_bytes(bytes(data))

    def flip_bit(self, device_offset: int, bit: int = 0) -> None:
        data = bytearray(self.flash.read_bytes())
        data[device_offset] ^= 1 << bit
        self.flash.write_bytes(bytes(data))

    def describe(self) -> dict:
        """The flash file as fcn_tools.flash reads it for the M3."""
        return flash_format.describe(self.flash.read_bytes(), "mps2-an385")

    def info(self) -> dict:
        """`fcn_flash info --target mps2-an385`, without the tool's operation counts."""
        done = self.tool("info", "--target", "mps2-an385")
        assert done.returncode == 0, f"fcn_flash info: {done.stdout}{done.stderr}"
        reported = json.loads(done.stdout)
        reported.pop("flash")
        return reported

    def readings_agree(self) -> dict:
        """fcn_tools.flash.describe() and `fcn_flash info` read the file the same way; the
        reading."""
        reported = self.info()
        assert self.describe() == reported, "fcn_tools.flash and fcn_flash info disagree"
        return reported

    # ----------------------------------------------------------------------------- the board

    def power_on(self, until: str, count: int = 1, timeout: float = RUN_TIMEOUT_S,
                 watchdog_expected: bool = False, boot: str = "boot") -> str:
        """One QEMU process (a power-on) until the console holds `count` matches of `until`,
        then a power-off; the console. Fails if it never does, or if a start reports a watchdog
        reset that `watchdog_expected` does not allow. `boot` "boot" is the bootloader,
        "boot_fault_<fault>" a fault-injection one (FAULT_BOOTS)."""
        self.runs += 1
        result = qemu.run(self.build[boot], self.flash, self.dir / f"run{self.runs}", timeout,
                          until=until, count=count)
        self._check_watchdog(result.uart0, watchdog_expected)
        if result.ended != "matched":
            pytest.fail(f"run {self.runs}: {count} x /{until}/ not on the console ({result.ended}"
                        f"); see {self.dir}/run{self.runs}/uart0.log\n{_tail(result.uart0)}",
                        pytrace=False)
        return result.uart0

    @contextlib.contextmanager
    def bridged(self, ports: PortBlock) -> Iterator["BridgedRun"]:
        """One QEMU process (a power-on) of the bootloader with UART1 on the UDP bus
        `ports.bus`, for the block of a with statement, which gets the running board and its
        bridge (BridgedRun). The parameters the update tests need (design: arm=, fault=, the
        sim port) come with the bridge's support for them.

        The bridge (fcn_tools.canbridge.Bridge, in run<N>/) listens first; QEMU connects to it
        as it starts, before the guest runs, and the block begins once it has. The block waits
        for what it needs itself (qemu.Board.wait_for()). Its end is a power-off: QEMU killed,
        then the bridge closed, so that the guest's last bytes still reach uart1.bin and the
        bus; a BridgeError of the close fails the test. A start after a WATCHDOG reset fails
        the test with UnexpectedWatchdog, as in power_on(): after the block, and in place of any
        failure of the block (an assertion, pytest.fail() or another exception, such as a
        library's timeout), which such a start more likely caused."""
        self.runs += 1
        path = self.dir / f"run{self.runs}"
        spec = f"udp:{ports.bus}"
        with canbridge.Bridge(spec, path) as bridge:
            board = qemu.Board(self.build["boot"], self.flash, path, uart1=bridge.chardev_args())
            board.start()
            try:
                self._wait_for_qemu(board, bridge, path)
                yield BridgedRun(board, bridge, spec, path)
            except (Exception, pytest.fail.Exception):
                # Any failure of the block, not only an assertion: a node reset while the block
                # waits on it can surface as a library's own error (udsoncan's TimeoutException,
                # its P2client being shorter than a restart). pytest's Failed is not an Exception.
                board.kill()
                self._check_watchdog(board.uart0(), watchdog_expected=False)
                raise
            finally:
                board.kill()
        self._check_watchdog(board.uart0(), watchdog_expected=False)

    def repeat_on_watchdog(self, attempt: Callable[[], _T],
                           expected_starts: tuple[str, ...] = ()) -> _T:
        """attempt()'s result; attempt() once more if it failed only by a start after a WATCHDOG
        reset (UnexpectedWatchdog, and nothing else wrong on the console: see TIMES), beside
        the starts the scenario causes after its power-on (`expected_starts`, their reset causes
        in order: ("REQUESTED",) for one ECUReset). attempt() makes its own flash file
        (factory(), which refuses an existing one): the first attempt's flash file moves to its
        run<N>/ with the run's other files, and is deleted with the board's flash files if the
        test passes. The repetition is a warning in pytest's summary and is written to
        repeated.txt. A second such start fails."""
        return self._repeat_once(attempt, expected_starts, stalls=False)

    def repeat_on_host_stall(self, attempt: Callable[[], _T],
                             expected_starts: tuple[str, ...] = ()) -> _T:
        """repeat_on_watchdog() for a run that updates the node with flasher(): attempt() once
        more also if it failed by FlasherStalled (see TIMES). A second failure of either kind
        fails."""
        return self._repeat_once(attempt, expected_starts, stalls=True)

    def _repeat_once(self, attempt: Callable[[], _T], expected_starts: tuple[str, ...],
                     stalls: bool) -> _T:
        try:
            return attempt()
        except UnexpectedWatchdog as error:
            if not _only_an_unexpected_watchdog(error.console, expected_starts):
                raise
            fatal = [line for line in error.console.splitlines()
                     if line.startswith("FATAL watchdog")]
            why = (f"had a start after a WATCHDOG reset that this scenario does not cause (host "
                   f"load? QEMU runs without -icount): {fatal[:3]}")
        except FlasherStalled as error:
            if not stalls:
                raise
            why = f"failed by a stall of the host: {error}"
        note = f"repeated once: run {self.runs} {why}; its files are in {self.dir}/run{self.runs}\n"
        (self.dir / "repeated.txt").write_text(note, encoding="utf-8")
        warnings.warn(note.rstrip(), stacklevel=3)  # in pytest's warnings summary
        if self.flash.exists():
            self.flash.replace(self.dir / f"run{self.runs}" / self.flash.name)
        return attempt()

    def flasher(self, run: "BridgedRun", *options: str,
                image: Path | None = None) -> FlasherRun:
        """python -m fcn_tools.flasher on the bus of the bridged() run `run`, with `options` and
        `image` (None: the options name the images), its report in run<N>/flash_report.json;
        what it did. FlasherStalled instead if it failed by a stall of the host (TIMES), with
        the step, its error and the guest's silences, so that repeat_on_host_stall() repeats
        the run; any other outcome is the test's to judge."""
        path = run.path / "flash_report.json"
        started = time.monotonic()
        status, report, stderr = tester.run_flasher(run.can, image, path, *options)
        flashed = FlasherRun(status, report, stderr, path, started, time.monotonic())
        silences = _stall_of(flashed, run.bridge)
        if silences:
            step = next(step for step in reversed(report["steps"]) if not step["ok"])
            pauses = ", ".join(f"{stop - begin:.2f} s at +{begin - started:.2f} s"
                               for begin, stop in silences)
            raise FlasherStalled(
                f"the flasher's step {step['name']} failed ({step['error']}) while the guest's "
                f"bytes paused and resumed ({pauses} from the flasher's start, host time): a "
                f"stall of the host, not a figure; see {path}")
        return flashed

    def _wait_for_qemu(self, board: qemu.Board, bridge: canbridge.Bridge, path: Path) -> None:
        deadline = time.monotonic() + CONNECT_TIMEOUT_S
        while not bridge.wait_connected(0.05):
            if not board.running() or time.monotonic() >= deadline:
                log = board.log_path.read_text(errors="replace") if board.log_path.exists() else ""
                pytest.fail(f"run {self.runs}: QEMU did not connect UART1 to the bridge "
                            f"({'it ended' if not board.running() else 'timeout'}); see "
                            f"{path}/qemu.log\n{_tail(log)}", pytrace=False)

    def _check_watchdog(self, console: str, watchdog_expected: bool) -> None:
        if "WATCHDOG" in _CAUSE.findall(console) and not watchdog_expected:
            raise UnexpectedWatchdog(
                f"run {self.runs}: a start after a WATCHDOG reset that this scenario does not "
                f"cause (host load? QEMU runs without -icount, so a loaded host can let the "
                f"watchdog expire): see {self.dir}/run{self.runs}/uart0.log\n{_tail(console)}",
                console)


@dataclasses.dataclass
class BridgedRun:
    """A power-on of TargetBoard.bridged(): the running board, its bridge, the bus they are on
    (a bus specification, fcn_tools.bus.open_bus()) and the run's directory, which keeps
    uart0.log, qemu.log, the bridge's uart1.bin and canbridge.json."""
    board: qemu.Board
    bridge: canbridge.Bridge
    can: str
    path: Path


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.splitlines()[-lines:])


@pytest.fixture
def board(target_build, workdir, request):
    """A TargetBoard in the test's work directory; its flash files are deleted if it passed."""
    if not qemu.available():
        _missing(f"{qemu.QEMU} not found", "install it: apt install qemu-system-arm")
    target_board = TargetBoard(target_build, workdir)
    yield target_board
    report = getattr(request.node, "rep_call", None)
    if report is not None and report.passed:
        for path in workdir.rglob("*.bin"):
            if path.name.startswith("flash"):
                path.unlink()
    # The images packed for the run are small, but of no use once the test passed either.
    if report is not None and report.passed:
        for path in workdir.glob("*.img"):
            path.unlink()

