# SPDX-License-Identifier: MIT
"""A reader of 32-bit little-endian ELF files, the Cortex-M3 build's programs, with nothing but
the standard library: their sections, program headers (segments) and symbols, and the bytes a
symbol or an address range holds in the file.

The target tests use it for the link contract (tests/target/test_link_contract.py: where the
retained cell lies, which PT_LOAD segments QEMU loads, where an image's vector table is), and
the harness to find a symbol's address. It reads what the linker wrote; it does not relocate,
and it knows nothing of DWARF.

    from fcn_tools import elf
    program = elf.read("fcn_boot_cm3.elf")
    program.symbol("s_cell").value, program.section(".retained").type == elf.SHT_NOBITS

Only what such files hold is accepted: ELFCLASS32, ELFDATA2LSB, version 1; anything else, and a
header or table that does not lie inside the file, raises ElfError.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

#: e_machine of an Arm (AArch32) program.
EM_ARM = 40
#: Section types.
SHT_NULL, SHT_PROGBITS, SHT_SYMTAB, SHT_STRTAB, SHT_NOBITS = 0, 1, 2, 3, 8
#: Section flags.
SHF_WRITE, SHF_ALLOC, SHF_EXECINSTR = 0x1, 0x2, 0x4
#: Program header types.
PT_NULL, PT_LOAD = 0, 1
#: Symbol types (the low four bits of st_info) and bindings (the high four).
STT_NOTYPE, STT_OBJECT, STT_FUNC, STT_SECTION, STT_FILE = 0, 1, 2, 3, 4
STB_LOCAL, STB_GLOBAL, STB_WEAK = 0, 1, 2
#: Special section indexes of a symbol.
SHN_UNDEF, SHN_ABS = 0, 0xFFF1

_IDENT = struct.Struct("<4sBBBB8x")
_HEADER = struct.Struct("<16xHHIIIIIHHHHHH")
_SECTION = struct.Struct("<IIIIIIIIII")
_SEGMENT = struct.Struct("<IIIIIIII")
_SYMBOL = struct.Struct("<IIIBBH")


class ElfError(ValueError):
    """The file is not an ELF file this reader takes, or is damaged."""


@dataclass(frozen=True)
class Section:
    index: int
    name: str
    type: int
    flags: int
    addr: int
    offset: int
    size: int

    @property
    def has_file_data(self) -> bool:
        """Whether the file holds the section's bytes (NOBITS, .bss and the like, has none)."""
        return self.type not in (SHT_NULL, SHT_NOBITS)


@dataclass(frozen=True)
class Segment:
    type: int
    offset: int
    vaddr: int
    paddr: int
    filesz: int
    memsz: int
    flags: int


@dataclass(frozen=True)
class Symbol:
    name: str
    value: int
    size: int
    type: int
    bind: int
    section_index: int


@dataclass(frozen=True)
class ElfFile:
    machine: int
    entry: int
    sections: tuple[Section, ...]
    segments: tuple[Segment, ...]
    symbols: tuple[Symbol, ...]
    data: bytes

    def section(self, name: str) -> Section:
        """The section `name`; KeyError if there is none."""
        for section in self.sections:
            if section.name == name:
                return section
        raise KeyError(f"no section {name}")

    def symbol(self, name: str) -> Symbol:
        """The first symbol called `name` (a global one before a local one); KeyError if none."""
        found = [s for s in self.symbols if s.name == name]
        if not found:
            raise KeyError(f"no symbol {name}")
        found.sort(key=lambda s: s.bind == STB_LOCAL)
        return found[0]

    def loads(self) -> tuple[Segment, ...]:
        """The PT_LOAD segments: what a loader (QEMU's -kernel) copies into memory."""
        return tuple(s for s in self.segments if s.type == PT_LOAD)

    def section_at(self, addr: int, size: int = 1) -> Section | None:
        """The allocated section whose addresses hold [addr, addr + size), or None."""
        for section in self.sections:
            if (section.flags & SHF_ALLOC and section.size
                    and section.addr <= addr and addr + size <= section.addr + section.size):
                return section
        return None

    def read(self, addr: int, size: int) -> bytes:
        """The `size` bytes the file holds for the addresses [addr, addr + size): from one
        allocated section with file data. ElfError if no section holds them all or the section
        has no bytes in the file (NOBITS)."""
        section = self.section_at(addr, size)
        if section is None:
            raise ElfError(f"no section holds 0x{addr:08x}+{size}")
        if not section.has_file_data:
            raise ElfError(f"0x{addr:08x} lies in {section.name}, which has no bytes in the file")
        start = section.offset + (addr - section.addr)
        return self.data[start:start + size]

    def symbol_bytes(self, name: str) -> bytes:
        """The bytes of the symbol `name` (st_size of them at its address)."""
        symbol = self.symbol(name)
        return self.read(symbol.value, symbol.size)


def _string(table: bytes, offset: int) -> str:
    if offset >= len(table):
        raise ElfError(f"a name at {offset} lies outside its string table")
    end = table.find(b"\0", offset)
    return table[offset:end if end >= 0 else len(table)].decode("utf-8", "replace")


def _slice(data: bytes, offset: int, size: int, what: str) -> bytes:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise ElfError(f"{what} ({offset}+{size}) lies outside the file ({len(data)} bytes)")
    return data[offset:offset + size]


def parse(data: bytes) -> ElfFile:
    """The ELF file `data`."""
    if len(data) < _HEADER.size:
        raise ElfError(f"{len(data)} bytes is too short for an ELF header")
    magic, elf_class, encoding, version, _abi = _IDENT.unpack_from(data)
    if magic != b"\x7fELF":
        raise ElfError("not an ELF file")
    if elf_class != 1:
        raise ElfError(f"ELF class {elf_class}: only 32-bit files (1) are read")
    if encoding != 1:
        raise ElfError(f"ELF data encoding {encoding}: only little-endian files (1) are read")
    if version != 1:
        raise ElfError(f"ELF version {version}")
    (_type, machine, _version, entry, phoff, shoff, _flags, _ehsize, phentsize, phnum,
     shentsize, shnum, shstrndx) = _HEADER.unpack_from(data)

    segments = []
    if phnum:
        if phentsize != _SEGMENT.size:
            raise ElfError(f"program header entries of {phentsize} bytes")
        table = _slice(data, phoff, phnum * phentsize, "the program header table")
        for i in range(phnum):
            (p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags,
             _align) = _SEGMENT.unpack_from(table, i * phentsize)
            segments.append(Segment(p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz,
                                    p_flags))

    raw = []
    if shnum:
        if shentsize != _SECTION.size:
            raise ElfError(f"section header entries of {shentsize} bytes")
        table = _slice(data, shoff, shnum * shentsize, "the section header table")
        raw = [_SECTION.unpack_from(table, i * shentsize) for i in range(shnum)]
    names = b""
    if raw:
        if shstrndx >= len(raw):
            raise ElfError(f"section name table index {shstrndx} of {len(raw)} sections")
        names = _slice(data, raw[shstrndx][4], raw[shstrndx][5], "the section name table")
    sections = tuple(
        Section(i, _string(names, r[0]) if names else "", r[1], r[2], r[3], r[4], r[5])
        for i, r in enumerate(raw))
    for section in sections:
        if section.has_file_data:
            _slice(data, section.offset, section.size, f"section {section.name}")

    symbols = []
    for i, r in enumerate(raw):
        if r[1] != SHT_SYMTAB:
            continue
        link, entsize = r[6], r[9]
        if entsize != _SYMBOL.size or link >= len(raw):
            raise ElfError(f"symbol table {sections[i].name}: entries of {entsize} bytes, "
                           f"string table {link}")
        table = _slice(data, r[4], r[5], f"symbol table {sections[i].name}")
        strings = _slice(data, raw[link][4], raw[link][5], "a symbol string table")
        for at in range(0, len(table) - len(table) % entsize, entsize):
            st_name, value, size, info, _other, shndx = _SYMBOL.unpack_from(table, at)
            symbols.append(Symbol(_string(strings, st_name), value, size, info & 0xF, info >> 4,
                                  shndx))

    return ElfFile(machine, entry, sections, tuple(segments), tuple(symbols), bytes(data))


def read(path: str | Path) -> ElfFile:
    """The ELF file at `path`."""
    return parse(Path(path).read_bytes())
