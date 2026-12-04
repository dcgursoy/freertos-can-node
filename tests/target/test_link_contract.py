"""The link contract of the Cortex-M3 build, read from the ELF files and the raw payloads.

QEMU's -kernel loader writes every PT_LOAD of the bootloader back at each reset, and the
retained cell has to survive a reset; the images run in place from a slot and are never loaded
from an ELF. So:
  - the cell symbol is at 0x2001FF00 in a NOBITS section in every ELF, and no PT_LOAD covers it
    (a loaded segment over it would be restored at every reset, and the reason lost);
  - every PT_LOAD of fcn_boot_cm3, its whole memory size from p_paddr, lies in BOOT (0x0, 64
    KiB), none in the PSRAM that holds the flash; the same for the fault-injection bootloaders of
    the tests (tests/cm3/CMakeLists.txt), which only fcn_boot_cm3 must not be, and for the
    FreeRTOS self-test, which QEMU loads in the bootloader's place;
  - each image's vector table is at its slot + 0x100 and 192 bytes long, and nothing of it is
    loaded outside its slot: the test payloads and the node (platform/cm3/node_main_cm3.c),
    each linked for slot A and for slot B;
  - in each raw payload (what is packed into a slot), word 0 lies in the RAM and words 1 to 47
    are 0 or odd inside the payload: the checks of lib/bootimg/bootimg_entry.h, written again
    here from docs/target.md's list of every check, as a second implementation.
"""
from __future__ import annotations

import struct

import pytest

from fcn_tools import elf
from fcn_tools import flash as flash_format
from fcn_tools import image as image_format

pytestmark = pytest.mark.target

CELL = 0x2001FF00
CELL_SIZE = 36  # plat_retained_cell_t
RAM_START = 0x20000000
BOOT_START, BOOT_SIZE = 0x00000000, 64 * 1024
PSRAM_START, PSRAM_SIZE = 0x21000000, 16 << 20
CPU_BASE = 0x21000000
TABLE_WORDS = 48
TABLE_SIZE = TABLE_WORDS * 4
KINDS = ("good", "reset", "fault", "hang", "nmihang", "loop")
#: The images linked per slot: the test payloads, and the node itself.
IMAGES = (*KINDS, "node")
SLOT_INDEX = {"a": 0, "b": 1}
#: The programs QEMU loads with -kernel: the bootloaders, and the FreeRTOS self-test
#: (tests/cm3/rtos_selftest.c), which is loaded in their place and whose cell has to survive
#: its own resets just the same.
BOOTLOADERS = ("fcn_boot_cm3", "fcn_boot_cm3_fault_no_select_table",
               "fcn_boot_cm3_fault_slot_write", "fcn_rtos_selftest_cm3")
#: What a fault-injection bootloader's first lines say (boot_main_cm3.c, FAULT INJECTION).
FAULT_MARK = b"fault-injection build"


def _elves(target_build) -> dict[str, elf.ElfFile]:
    files = {"fcn_boot_cm3": elf.read(target_build["boot"])}
    for fault in ("no_select_table", "slot_write"):
        files[f"fcn_boot_cm3_fault_{fault}"] = elf.read(target_build[f"boot_fault_{fault}"])
    files["fcn_rtos_selftest_cm3"] = elf.read(target_build["rtos_selftest"])
    for kind in IMAGES:
        for slot in SLOT_INDEX:
            files[_image_name(kind, slot)] = elf.read(target_build[f"{kind}_{slot}.elf"])
    return files


def _image_name(kind: str, slot: str) -> str:
    """The name of an image's ELF: fcn_node_cm3_<slot> for the node, payload_<kind>_<slot>."""
    return f"fcn_node_cm3_{slot}" if kind == "node" else f"payload_{kind}_{slot}"


@pytest.fixture(scope="module")
def elves(target_build) -> dict[str, elf.ElfFile]:
    return _elves(target_build)


def _overlaps(start: int, size: int, other_start: int, other_size: int) -> bool:
    return start < other_start + other_size and other_start < start + size


def test_every_elf_is_for_the_cortex_m3(elves):
    for name, image in elves.items():
        assert image.machine == elf.EM_ARM, name


def test_the_cell_is_at_0x2001ff00_in_a_nobits_section_that_no_segment_loads(elves):
    for name, image in elves.items():
        cell = image.symbol("cm3_retained_cell")
        assert cell.value == CELL, f"{name}: the cell at 0x{cell.value:08x}"
        assert cell.size == CELL_SIZE, f"{name}: the cell is {cell.size} bytes"
        section = image.section_at(CELL, CELL_SIZE)
        assert section is not None and section.name == ".retained", name
        assert not section.has_file_data, f"{name}: {section.name} has bytes in the file"
        for segment in image.loads():
            for start in (segment.vaddr, segment.paddr):
                assert not _overlaps(start, segment.memsz, CELL, CELL_SIZE), (
                    f"{name}: a PT_LOAD at 0x{start:08x}+0x{segment.memsz:x} covers the cell, "
                    f"which QEMU would then write back at every reset")


@pytest.mark.parametrize("name", BOOTLOADERS)
def test_the_bootloader_is_loaded_into_boot_only(elves, name):
    boot = elves[name]
    loads = boot.loads()
    assert loads, "the bootloader has no PT_LOAD"
    for segment in loads:
        assert BOOT_START <= segment.paddr
        assert segment.paddr + segment.memsz <= BOOT_START + BOOT_SIZE, (
            f"PT_LOAD at 0x{segment.paddr:08x}+0x{segment.memsz:x} leaves BOOT")
        assert not _overlaps(segment.paddr, segment.memsz, PSRAM_START, PSRAM_SIZE)
        assert not _overlaps(segment.vaddr, segment.filesz, PSRAM_START, PSRAM_SIZE)
    # Its own table at 0x0: the stack below the cell, a Thumb reset handler in BOOT.
    stack, reset = struct.unpack("<II", boot.read(0x0, 8))
    assert stack == CELL
    assert reset & 1 and reset < BOOT_SIZE


def test_only_the_tests_bootloaders_hold_a_fault(target_build):
    assert FAULT_MARK not in target_build["boot"].read_bytes()
    for fault in ("no_select_table", "slot_write"):
        assert FAULT_MARK in target_build[f"boot_fault_{fault}"].read_bytes(), fault


def test_each_image_has_its_192_byte_table_at_its_slot_plus_0x100(elves):
    for kind in IMAGES:
        for slot, index in SLOT_INDEX.items():
            image = elves[_image_name(kind, slot)]
            table = CPU_BASE + flash_format.SLOTS[index][0] + image_format.HEADER_SIZE
            vectors = image.section(".vectors")
            assert (vectors.addr, vectors.size) == (table, TABLE_SIZE), f"{kind}_{slot}"
            assert table % 256 == 0
            # Nothing of the image is loaded outside its slot (the RAM sections are NOLOAD,
            # .data's initial values lie in the slot: p_paddr).
            slot_start = CPU_BASE + flash_format.SLOTS[index][0]
            for segment in image.loads():
                assert slot_start <= segment.paddr
                assert segment.paddr + segment.filesz <= slot_start + flash_format.SLOTS[index][1]


@pytest.mark.parametrize("kind", IMAGES)
@pytest.mark.parametrize("slot", sorted(SLOT_INDEX))
def test_each_payload_table_points_into_the_ram_and_its_own_code(target_build, kind, slot):
    raw = target_build[f"{kind}_{slot}"].read_bytes()
    index = SLOT_INDEX[slot]
    table = CPU_BASE + flash_format.SLOTS[index][0] + image_format.HEADER_SIZE
    words = struct.unpack(f"<{TABLE_WORDS}I", raw[:TABLE_SIZE])
    code = (table + TABLE_SIZE, table + len(raw))
    assert words[0] % 8 == 0 and RAM_START < words[0] <= CELL, f"word 0 0x{words[0]:08x}"
    assert words[1] != 0, "no reset handler"
    assert words[2] != 0 and words[3] != 0, "no NMI or HardFault handler"
    for n, word in enumerate(words[1:], start=1):
        if word == 0:
            continue
        assert word & 1, f"word {n} 0x{word:08x} is not a Thumb address"
        assert code[0] <= (word & ~1) < code[1], (
            f"word {n} 0x{word:08x} lies outside the payload's code "
            f"[0x{code[0]:08x}, 0x{code[1]:08x})")
    # The ELF's table is the payload's first 192 bytes.
    image = elf.read(target_build[f"{kind}_{slot}.elf"])
    assert image.read(table, TABLE_SIZE) == raw[:TABLE_SIZE]


@pytest.mark.parametrize("slot", sorted(SLOT_INDEX))
def test_the_node_keeps_its_ram_below_its_main_stack_and_the_cell(elves, slot):
    """The node's RAM (.data, .bss, the heap and the task stacks among them) ends below the main
    stack, which ends at the cell: what image.ld asserts at the link, read again from the ELF.
    The RAM is 127.75 KiB below the cell (memory.ld; docs/target.md, The memory map)."""
    image = elves[_image_name("node", slot)]
    assert image.symbol("__stack_top").value == CELL
    ram = [section for section in image.sections
           if section.size and RAM_START <= section.addr < CELL and section.name != ".retained"]
    assert ram, "no section in the RAM"
    end = max(section.addr + section.size for section in ram)
    stack = image.symbol("__stack_bottom").value
    assert end <= stack < CELL, (f"the RAM sections end at 0x{end:08x}, the main stack starts at "
                                 f"0x{stack:08x}")
    assert CELL - RAM_START == 127 * 1024 + 768
