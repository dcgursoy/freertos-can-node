# SPDX-License-Identifier: MIT
"""fcn_boot's jump (platform/posix/boot_main.c, step 4, load_payload()): the header is read back
and the payload copied into a memory file, whose SHA-256 must be the one the header names before
it is started. Two edges no update in the system tests reaches: an image whose payload fills its
slot, which lib/image allows and the read-back must allow too, and a payload that changes in the
flash file between select's validation and the copy, which must not be started.

The image is the test payload fcn_payload_crash (tests/tools/payload.c) followed by zero bytes,
which an ELF program runs with: it ends at once with IMAGE_FAULT (13), after one line in its own
--log-file. No bus, no retained cell and no waits: fcn_boot without a cell writes no hand-off,
and a confirmed image or a trial costs at most one program of the flash.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from fcn_tools import flash as flash_decoder
from fcn_tools import image as image_format
from fcn_tools import paths
from fcn_tools.node import BOOT_JUMP_FAILED, RESET_IMAGE_FAULT

FULL_PAYLOAD = image_format.HOST_SLOT_SIZE - image_format.HEADER_SIZE


def binary(path: Path) -> Path:
    if not path.exists():
        pytest.fail(f"{path} not found: build it with scripts/build.sh release", pytrace=False)
    return path


def flash_tool(*args) -> dict:
    run = subprocess.run([str(binary(paths.flash_tool_binary())), *map(str, args)],
                         capture_output=True, text=True, timeout=60, check=False)
    assert run.returncode == 0, f"fcn_flash {args}: {run.returncode}\n{run.stdout}{run.stderr}"
    return json.loads(run.stdout)


def program_image(tmp_path: Path, name: str, payload_size: int, version: str) -> Path:
    """An image whose payload is fcn_payload_crash padded with zero bytes to `payload_size`."""
    program = binary(paths.tool_binary("fcn_payload_crash")).read_bytes()
    assert len(program) < payload_size, "the payload program does not fit the padded size"
    path = tmp_path / f"{name}.img"
    path.write_bytes(image_format.pack(program + bytes(payload_size - len(program)),
                                       image_format.parse_version(version),
                                       image_format.TARGETS["host"]))
    return path


def start(boot: Path, flash: Path, workdir: Path, env: dict | None = None):
    """fcn_boot (or a variant of it) on `flash`, without a cell; the payload logs to its own file.
    Returns the finished process, the bootloader's log and the payload's log ("" if missing)."""
    boot_log = workdir / "boot.log"
    payload_log = workdir / "payload.log"
    run = subprocess.run([str(binary(boot)), "--flash-file", str(flash), "--log-file",
                          str(boot_log), "--", "--log-file", str(payload_log)],
                         capture_output=True, text=True, timeout=60, check=False, env=env)
    return run, text_of(boot_log), text_of(payload_log)


def text_of(path: Path) -> str:
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize("slot", ["A", "B"])
def test_an_image_whose_payload_fills_its_slot_is_started(tmp_path, slot):
    """The largest payload lib/image allows (slot size - 256 bytes, check 9 of image.h) ends at
    the slot's last byte. fcn_boot reads the header back with the same bound and starts it: the
    confirmed factory image in slot A, and a trial staged in slot B."""
    flash = tmp_path / "flash.bin"
    full = program_image(tmp_path, "full", FULL_PAYLOAD, "1.2.0")
    assert full.stat().st_size == image_format.HOST_SLOT_SIZE
    if slot == "A":
        flash_tool("factory", "--flash-file", flash, "--no-wait", full)
    else:
        flash_tool("factory", "--flash-file", flash, "--no-wait",
                   program_image(tmp_path, "small", 300_000, "1.0.0"))
        assert flash_tool("stage", "--flash-file", flash, "--no-wait", full)["slot"] == "B"

    run, boot_log, payload_log = start(paths.boot_binary(), flash, tmp_path)

    assert run.returncode == RESET_IMAGE_FAULT, f"{run.returncode}\n{run.stderr}"
    address = dict(zip(flash_decoder.SLOT_NAMES, flash_decoder.SLOTS))[slot][0]
    assert f"jump: slot {slot} at 0x{address:06x}, payload {FULL_PAYLOAD} bytes" in boot_log
    assert "does not read back as validated" not in run.stderr
    assert "payload crash: no hand-off" in payload_log


def test_a_payload_changed_after_its_validation_is_not_started(tmp_path):
    """Another process changes one byte of the payload in the flash file after select validated
    the slot (fcn_boot_changed, tests/tools/boot_changed.c, does it just before the copy): the
    copy's SHA-256 is not the header's, and fcn_boot ends with 42 and starts nothing. The byte
    is in the zero padding, so the changed copy would still run if it were started."""
    flash = tmp_path / "flash.bin"
    payload_size = 300_000
    flash_tool("factory", "--flash-file", flash, "--no-wait",
               program_image(tmp_path, "a", payload_size, "1.0.0"))
    # The fcn_boot_changed of the build whose fcn_boot runs (the asan one in the asan run).
    changed = binary(paths.boot_binary().with_name("fcn_boot_changed"))
    last = flash_decoder.SLOTS[0][0] + image_format.HEADER_SIZE + payload_size - 1

    # Unchanged, the variant is fcn_boot: the image runs.
    plain = tmp_path / "plain"
    plain.mkdir()
    run, boot_log, payload_log = start(changed, flash, plain)
    assert run.returncode == RESET_IMAGE_FAULT, run.stderr
    assert "jump: slot A" in boot_log and "payload crash: no hand-off" in payload_log

    before = flash.read_bytes()
    env = {**os.environ, "FCN_BOOT_CHANGE_FLASH": str(flash), "FCN_BOOT_CHANGE_AT": hex(last)}
    run, boot_log, payload_log = start(changed, flash, tmp_path, env)

    assert run.returncode == BOOT_JUMP_FAILED, run.stderr
    assert "fcn_boot: the payload of slot A changed after its validation" in run.stderr
    assert "select: slot A" in boot_log and "jump:" not in boot_log
    assert payload_log == ""
    after = flash.read_bytes()
    assert after[last] == before[last] ^ 0x01
    assert after[:last] + after[last + 1:] == before[:last] + before[last + 1:]
