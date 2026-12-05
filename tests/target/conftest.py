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

TIMES. QEMU runs without -icount, as fast as the host lets it: a time here is never a figure,
and a test waits for an outcome with a timeout far above what it needs. The one thing host load
can change is a watchdog expiry where none was meant (the bootloader arms 2 s for the image's
start, the payload 500 ms): a reset cause WATCHDOG a test did not expect fails it with a
"host load?" hint, so that it is not mistaken for a bootloader bug.

ARTIFACTS. The UART logs stay in the work directory; the flash files only when the test fails
(2 MiB each), so that CI's upload holds what a failure needs.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from fcn_tools import flash as flash_format
from fcn_tools import image as image_format
from fcn_tools import paths, qemu

#: The kinds of tests/cm3/payload.
PAYLOAD_KINDS = ("good", "reset", "fault", "hang", "nmihang", "loop")
SLOT_LETTERS = ("a", "b")
#: The fault-injection bootloaders (tests/cm3/CMakeLists.txt), for power_on(boot=...).
FAULT_BOOTS = ("no_select_table", "slot_write")

#: How long a test waits for what it expects in one power-on. No figure (see TIMES): far above
#: what the scenario needs (the longest, payload-nmihang, needs 3 x 2 x 2 s of guest time).
RUN_TIMEOUT_S = 90.0

_CAUSE = re.compile(r"fcn_boot \S+ starting: reset cause (\w+)")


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
        causes = _CAUSE.findall(result.uart0)
        if "WATCHDOG" in causes and not watchdog_expected:
            pytest.fail(f"run {self.runs}: a start after a WATCHDOG reset that this scenario does "
                        f"not cause (host load? QEMU runs without -icount, so a loaded host can "
                        f"let the watchdog expire): see {self.dir}/run{self.runs}/uart0.log\n"
                        f"{_tail(result.uart0)}", pytrace=False)
        if result.ended != "matched":
            pytest.fail(f"run {self.runs}: {count} x /{until}/ not on the console ({result.ended}"
                        f"); see {self.dir}/run{self.runs}/uart0.log\n{_tail(result.uart0)}",
                        pytrace=False)
        return result.uart0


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

