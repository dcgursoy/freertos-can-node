# SPDX-License-Identifier: MIT
"""fcn_tools.elf, the ELF32 reader of the target tests, on files made here byte by byte (the
host has no Arm linker to make them, and a hand-made file says exactly what it holds): its
sections, segments and symbols, the bytes of a symbol and of an address range, a NOBITS
section that has no bytes, and the files it refuses."""
from __future__ import annotations

import struct

import pytest

from fcn_tools import elf


def make_elf(sections, segments=(), symbols=(), elf_class=1, encoding=1, machine=elf.EM_ARM,
             entry=0x21) -> bytes:
    """An ELF32 file. sections: (name, type, flags, addr, data or a NOBITS size); segments:
    (type, vaddr, paddr, section name or None, memsz); symbols: (name, value, size, type, bind,
    section name)."""
    names = [s[0] for s in sections] + [".symtab", ".strtab", ".shstrtab"]
    shstr = b"\0"
    name_at = {}
    for name in names:
        name_at[name] = len(shstr)
        shstr += name.encode() + b"\0"
    strtab = b"\0"
    sym_entries = [struct.pack("<IIIBBH", 0, 0, 0, 0, 0, 0)]
    index_of = {s[0]: i + 1 for i, s in enumerate(sections)}
    for name, value, size, typ, bind, section in symbols:
        sym_entries.append(struct.pack("<IIIBBH", len(strtab), value, size, (bind << 4) | typ, 0,
                                       index_of[section]))
        strtab += name.encode() + b"\0"
    symtab = b"".join(sym_entries)

    phoff = 52
    body = bytearray(b"\0" * (phoff + 32 * len(segments)))
    placed = {}
    headers = [struct.pack("<10I", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)]
    for name, typ, flags, addr, data in sections:
        offset = len(body)
        if typ == elf.SHT_NOBITS:
            size = data
        else:
            body += data
            size = len(data)
        placed[name] = (offset, size, addr)
        headers.append(struct.pack("<10I", name_at[name], typ, flags, addr, offset, size, 0, 0, 4,
                                   0))
    strtab_index = len(sections) + 2
    for name, typ, data, link, entsize in ((".symtab", elf.SHT_SYMTAB, symtab, strtab_index, 16),
                                           (".strtab", elf.SHT_STRTAB, strtab, 0, 0),
                                           (".shstrtab", elf.SHT_STRTAB, shstr, 0, 0)):
        offset = len(body)
        body += data
        headers.append(struct.pack("<10I", name_at[name], typ, 0, 0, offset, len(data), link, 0,
                                   4, entsize))
    shoff = len(body)
    body += b"".join(headers)
    for i, (typ, vaddr, paddr, section, memsz) in enumerate(segments):
        offset, filesz = (placed[section][0], placed[section][1]) if section else (0, 0)
        struct.pack_into("<8I", body, phoff + 32 * i, typ, offset, vaddr, paddr, filesz, memsz, 5,
                         4)
    ident = b"\x7fELF" + bytes([elf_class, encoding, 1, 0]) + b"\0" * 8
    struct.pack_into("<16sHHIIIIIHHHHHH", body, 0, ident, 2, machine, 1, entry, phoff, shoff, 0,
                     52, 32, len(segments), 40, len(headers), len(headers) - 1)
    return bytes(body)


VECTORS = struct.pack("<4I", 0x2001FF00, 0x210021C1, 0x210021C9, 0x210021D1)
TEXT = bytes(range(64))
DATA = b"\x11\x22\x33\x44"


def sample() -> bytes:
    return make_elf(
        sections=[(".vectors", elf.SHT_PROGBITS, elf.SHF_ALLOC, 0x21002100, VECTORS),
                  (".text", elf.SHT_PROGBITS, elf.SHF_ALLOC | elf.SHF_EXECINSTR, 0x210021C0, TEXT),
                  (".data", elf.SHT_PROGBITS, elf.SHF_ALLOC | elf.SHF_WRITE, 0x20000000, DATA),
                  (".retained", elf.SHT_NOBITS, elf.SHF_ALLOC | elf.SHF_WRITE, 0x2001FF00, 36)],
        segments=[(elf.PT_LOAD, 0x21002100, 0x21002100, ".vectors", 16),
                  (elf.PT_LOAD, 0x20000000, 0x21002200, ".data", 4)],
        symbols=[("cm3_retained_cell", 0x2001FF00, 36, elf.STT_OBJECT, elf.STB_GLOBAL,
                  ".retained"),
                 ("build_id", 0x210021C4, 8, elf.STT_OBJECT, elf.STB_GLOBAL, ".text"),
                 ("value", 0x20000000, 4, elf.STT_OBJECT, elf.STB_LOCAL, ".data"),
                 ("value", 0x20000000, 4, elf.STT_OBJECT, elf.STB_GLOBAL, ".data")])


def test_sections_segments_and_symbols():
    program = elf.parse(sample())
    assert (program.machine, program.entry) == (elf.EM_ARM, 0x21)
    assert [s.name for s in program.sections] == ["", ".vectors", ".text", ".data", ".retained",
                                                  ".symtab", ".strtab", ".shstrtab"]
    retained = program.section(".retained")
    assert (retained.type, retained.addr, retained.size, retained.has_file_data) == (
        elf.SHT_NOBITS, 0x2001FF00, 36, False)
    assert [(s.paddr, s.vaddr, s.filesz, s.memsz) for s in program.loads()] == [
        (0x21002100, 0x21002100, 16, 16), (0x21002200, 0x20000000, 4, 4)]
    cell = program.symbol("cm3_retained_cell")
    assert (cell.value, cell.size, cell.type, cell.bind) == (0x2001FF00, 36, elf.STT_OBJECT,
                                                             elf.STB_GLOBAL)
    assert program.section_at(cell.value) is retained
    # Of two symbols with one name, the global one.
    assert program.symbol("value").bind == elf.STB_GLOBAL
    with pytest.raises(KeyError):
        program.symbol("nothing")
    with pytest.raises(KeyError):
        program.section(".bss")


def test_the_bytes_of_a_symbol_and_of_an_address_range():
    program = elf.parse(sample())
    assert program.symbol_bytes("build_id") == TEXT[4:12]
    assert program.read(0x21002100, 16) == VECTORS
    assert program.read(0x21002104, 4) == struct.pack("<I", 0x210021C1)
    assert program.symbol_bytes("value") == DATA
    with pytest.raises(elf.ElfError, match="no bytes in the file"):
        program.symbol_bytes("cm3_retained_cell")
    with pytest.raises(elf.ElfError, match="no section holds"):
        program.read(0x21002100, 17)                          # runs past .vectors
    assert program.section_at(0x30000000) is None


def test_read_from_a_path(tmp_path):
    path = tmp_path / "p.elf"
    path.write_bytes(sample())
    assert elf.read(path).symbol("build_id").size == 8


@pytest.mark.parametrize("data, message", [
    (b"\x7fELF", "too short"),
    (b"\0" * 64, "not an ELF file"),
    (make_elf([], elf_class=2), "only 32-bit"),
    (make_elf([], encoding=2), "only little-endian"),
    (sample()[:200], "outside the file"),
])
def test_files_it_refuses(data, message):
    with pytest.raises(elf.ElfError, match=message):
        elf.parse(data)
