# SPDX-License-Identifier: MIT
"""The flash file of the Cortex-M3 build on the host: `fcn_flash --target mps2-an385` (factory,
stage and info for images of IMAGE_TARGET_MPS2_AN385, with lib/bootimg's vector-table check at
factory and stage) and fcn_tools.flash's target and QEMU's 16 MiB file form. No QEMU and no
cross build: the images are made here, a vector table and a few bytes of "code" that no CPU
runs, linked (by their addresses) for slot A or slot B as the bootloader's check sees them
(lib/bootimg/bootimg_entry.h). The real images, in QEMU, are tests/target's."""
from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path

import pytest

from fcn_tools import flash as flash_decoder
from fcn_tools import image as image_format
from fcn_tools import paths

#: The AN385's map, as platform/cm3/cm3_flash.c and flash_tool.c's AN385_MAP give it.
CPU_BASE = 0x21000000
STACK = 0x2001FF00
TABLE_WORDS = 48


def run(*args) -> subprocess.CompletedProcess:
    tool = paths.flash_tool_binary()
    if not tool.exists():
        pytest.fail(f"{tool} not found: build it with scripts/build.sh release", pytrace=False)
    return subprocess.run([str(tool), *map(str, args)], capture_output=True, text=True,
                          timeout=60, check=False)


def payload(slot: int, code: int = 512, reset_thumb: bool = True, stack: int = STACK) -> bytes:
    """A payload linked for `slot`: its table at the slot's payload, the reset, NMI and
    HardFault handlers in its code, the other vectors 0."""
    table = CPU_BASE + flash_decoder.SLOTS[slot][0] + image_format.HEADER_SIZE
    handler = table + TABLE_WORDS * 4 + (1 if reset_thumb else 0)
    words = [stack, handler, table + TABLE_WORDS * 4 + 9, table + TABLE_WORDS * 4 + 17]
    words += [0] * (TABLE_WORDS - len(words))
    return struct.pack(f"<{TABLE_WORDS}I", *words) + bytes(range(256)) * (code // 256)


def image(tmp_path: Path, name: str, data: bytes, version: str = "1.0.0",
          target: str = "mps2-an385") -> Path:
    path = tmp_path / f"{name}.img"
    path.write_bytes(image_format.pack(data, image_format.parse_version(version),
                                       image_format.TARGETS[target]))
    return path


def info(flash: Path, target: str) -> dict:
    done = run("info", "--flash-file", flash, "--target", target)
    assert done.returncode == 0, done.stderr
    reported = json.loads(done.stdout)
    reported.pop("flash")
    return reported


def test_factory_and_stage_for_the_m3_and_both_readings_agree(tmp_path):
    flash = tmp_path / "flash.bin"
    done = run("factory", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
               image(tmp_path, "a", payload(0)))
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert (out["target"], out["slot"], out["event"]) == ("mps2-an385", "A", "adopt")

    staged = run("stage", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
                 image(tmp_path, "b", payload(1), version="1.1.0"))
    assert staged.returncode == 0, staged.stderr
    assert (json.loads(staged.stdout)["target"], json.loads(staged.stdout)["slot"]) == (
        "mps2-an385", "B")

    reported = info(flash, "mps2-an385")
    assert [s["validation"] for s in reported["slots"]] == ["ok", "ok"]
    assert [s["state"] for s in reported["slots"]] == ["confirmed", "trial"]
    assert flash_decoder.describe(flash.read_bytes(), "mps2-an385") == reported
    # Read as a host flash, the same file holds images of another target.
    host = info(flash, "host")
    assert [s["validation"] for s in host["slots"]] == ["bad_target", "bad_target"]
    assert flash_decoder.describe(flash.read_bytes()) == host

    # QEMU's file of the PSRAM: the device, then erased PSRAM; the same reading.
    qemu_file = flash.read_bytes() + b"\xff" * (flash_decoder.QEMU_FILE_SIZE - flash_decoder.SIZE)
    assert flash_decoder.describe(qemu_file, "mps2-an385") == reported


def test_encode_entry_writes_the_entries_fcn_flash_writes(tmp_path):
    """fcn_tools.flash.encode_entry() (the target tests' rewritten trial record) against the
    entries fcn_flash wrote: each decoded and encoded again is the same bytes, but for its
    attempt fields, which encode_entry() leaves erased."""
    flash = tmp_path / "flash.bin"
    assert run("factory", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
               image(tmp_path, "a", payload(0))).returncode == 0
    assert run("stage", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
               image(tmp_path, "b", payload(1), version="1.1.0")).returncode == 0
    data = flash.read_bytes()
    field, body_size, entry_size, stride = flash_decoder.entry_sizes()
    meta = flash_decoder.read_metadata(data[:flash_decoder.META_SIZE])
    assert meta.entries_used >= 3
    events = []
    for index in range(meta.entries_used):
        entry = data[index * stride:index * stride + entry_size]
        record = flash_decoder.decode_entry(entry)
        if record is None:  # an entry fcn_flash began and did not commit
            continue
        events.append(record.event)
        assert flash_decoder.encode_record(record) == entry[:flash_decoder.RECORD_SIZE]
        encoded = flash_decoder.encode_entry(record)
        assert len(encoded) == entry_size
        assert encoded[:body_size + field] == entry[:body_size + field]
        assert encoded[body_size + field:] == b"\xff" * (entry_size - body_size - field)
        assert flash_decoder.decode_entry(encoded) == record
    assert events[0] == "adopt" and events[-1] == "commit"
    # A changed field is a new CRC and a new commit field, and still decodes.
    newest = meta.newest
    renamed = flash_decoder.Record(newest.seq, newest.event, newest.event_slot, (
        newest.slots[0], flash_decoder.SlotRecord("trial", newest.slots[1].version, b"\x5a" * 32)))
    assert flash_decoder.decode_entry(flash_decoder.encode_entry(renamed)) == renamed
    with pytest.raises(ValueError):
        flash_decoder.encode_record(flash_decoder.Record(1, "adopt", 0, (
            flash_decoder.SlotRecord("confirmed", 0, b"\x00" * 31), newest.slots[1])))


@pytest.mark.parametrize("name, data, verdict", [
    ("linked for slot B", payload(1), "bad_vector_table:reset"),
    ("Thumb bit cleared", payload(0, reset_thumb=False), "bad_vector_table:reset"),
    ("stack in the retained cell", payload(0, stack=STACK + 8), "bad_vector_table:stack"),
    ("no code after the table", payload(0, code=0), "bad_vector_table:payload_size"),
])
def test_factory_refuses_an_image_the_bootloader_cannot_start_from_slot_a(tmp_path, name, data,
                                                                         verdict):
    flash = tmp_path / "flash.bin"
    refused = run("factory", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
                  image(tmp_path, "x", data))
    assert refused.returncode == 2, (name, refused.stdout, refused.stderr)
    assert json.loads(refused.stdout)["detail"] == verdict, name
    assert not flash.exists()


def test_stage_refuses_an_image_linked_for_the_other_slot_before_writing(tmp_path):
    flash = tmp_path / "flash.bin"
    assert run("factory", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
               image(tmp_path, "a", payload(0))).returncode == 0
    before = flash.read_bytes()
    wrong = run("stage", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
                image(tmp_path, "a2", payload(0), version="1.1.0"))
    assert wrong.returncode == 2
    assert json.loads(wrong.stdout)["detail"] == "bad_vector_table:reset at address 0x102000"
    assert flash.read_bytes() == before                      # nothing erased, nothing written
    # A host image is refused by lib/image (in the writer), as on the host.
    host = run("stage", "--flash-file", flash, "--no-wait", "--target", "mps2-an385",
               image(tmp_path, "h", payload(1), target="host"))
    assert host.returncode == 2
    assert json.loads(host.stdout)["detail"] == "invalid at address 0x102000, writer failed"


def test_the_host_target_is_the_default_and_checks_no_table(tmp_path):
    flash = tmp_path / "flash.bin"
    # A host image needs no vector table: one linked for B goes into A.
    done = run("factory", "--flash-file", flash, "--no-wait",
               image(tmp_path, "h", payload(1), target="host"))
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["target"] == "host"
    m3 = run("factory", "--flash-file", tmp_path / "m3.bin", "--no-wait", "--target", "host",
             image(tmp_path, "m", payload(0)))
    assert m3.returncode == 2 and json.loads(m3.stdout)["detail"] == "bad_target"
    bad = run("info", "--flash-file", flash, "--target", "cortex")
    assert bad.returncode == 1 and "invalid --target" in bad.stderr


def test_the_decoder_refuses_other_sizes_and_targets():
    with pytest.raises(ValueError, match="2105344 bytes"):
        flash_decoder.describe(b"\xff" * 4096)
    with pytest.raises(ValueError, match="unknown target"):
        flash_decoder.describe(b"\xff" * flash_decoder.SIZE, "cortex")


def test_factory_state_is_erased_with_images_and_no_record():
    a = image_format.pack(payload(0), image_format.parse_version("1.0.0"), 2)
    b = image_format.pack(payload(1), image_format.parse_version("1.1.0"), 2)
    data = flash_decoder.factory_state({0: a, 1: b})
    assert len(data) == flash_decoder.SIZE
    described = flash_decoder.describe(data, "mps2-an385")
    assert described["metadata"]["have_record"] is False
    assert [s["validation"] for s in described["slots"]] == ["ok", "ok"]
    assert data[:flash_decoder.META_SIZE] == b"\xff" * flash_decoder.META_SIZE
    assert flash_decoder.factory_state({}) == b"\xff" * flash_decoder.SIZE
    with pytest.raises(ValueError):
        flash_decoder.factory_state({2: a})
    with pytest.raises(ValueError):
        flash_decoder.factory_state({0: b"\0" * (flash_decoder.SLOTS[0][1] + 1)})


def test_the_decoder_cli_takes_a_target(tmp_path, capsys):
    path = tmp_path / "f.bin"
    path.write_bytes(flash_decoder.factory_state(
        {0: image_format.pack(payload(0), image_format.parse_version("1.0.0"), 2)}))
    assert flash_decoder.main(["info", "--target", "mps2-an385", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["slots"][0]["validation"] == "ok"
    assert flash_decoder.main(["info", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["slots"][0]["validation"] == "bad_target"
