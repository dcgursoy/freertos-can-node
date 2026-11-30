#!/usr/bin/env python3
"""Fail on printf and scanf conversions that newlib-nano does not have, in C sources.

    format_check_nano.py [--compile-db <compile_commands.json> --root <dir>] [<file> ...]

The cm3 build links newlib-nano (--specs=nano.specs). Its formatted I/O knows the length
modifiers h, l and L only and, unless a program links _printf_float in (none does), no
floating point. It does not fail on the others: it prints the rest of the conversion as text,
or nothing, or the wrong number, and goes on. Measured with snprintf in QEMU (arm-none-eabi-gcc
13.2.1, Ubuntu's newlib 4.4): "%llu" of 12345678901 gives "lu", "%zu", "%jd" and "%td" give
"zu", "jd" and "td", "%hhu" of 200 gives "hu", and "%.2f" and "%g" give "". gcc's -Wformat
checks a format string against the full C library and cannot see any of this. So every string
literal is read as a possible format string (a literal can reach vsnprintf through any macro
or wrapper; the project's log calls are one), and the script reports:

  - a conversion with the length modifier hh, ll, j, z or t, or with L (long double);
  - a floating-point conversion: a, A, e, E, f, F, g, G;
  - a <inttypes.h> macro that a C library may define as an "hh", "ll" or "j" conversion,
    outside the literal, where the first rule cannot see it: the 8-bit ones PRI*8,
    PRI*LEAST8, PRI*FAST8, the 64-bit ones PRI*64, PRI*LEAST64, PRI*FAST64, the
    greatest-width PRI*MAX, and the SCN* form of each. Asked with -E, this newlib's
    <inttypes.h> (cortex-m3, nano.specs) makes PRIu8 and PRIuLEAST8 "hh" "u", which compiles
    without a warning under -Wformat=2 and is the case this rule is for; it makes PRIuFAST8
    and PRIuMAX a plain "u", and defines no PRI*64 and no SCN*8. The rule takes the whole
    set by name and does not depend on what one build of newlib picks: another one may make
    PRIuFAST8 "hh" "u" or PRIuMAX "ll" "u". A plain "u" is still reported; printing such a
    value through a cast to unsigned with "%u" says the same and works with every library.

The files given are read as written, with all three rules. But the text of a source file does
not show what a macro outside the literal adds to a conversion, and a project macro can add
anything: with #define FCN_PRIuSIZE "zu", the literal of "%" FCN_PRIuSIZE is a bare "%". So
--compile-db also runs every translation unit of a compile database through its own compile
command with -E in place of -c, and applies the first two rules to the literals of what the
compiler made of it, every macro expanded. (The third rule is one of the source text: in the
preprocessed text the macro names are gone.) A finding there is reported at the file and line
that gcc's line markers give for it, where the macro was used, and only for a file under
--root that is not under <root>/third_party: the build compiles the FreeRTOS kernel and Unity
as well, and they are not the project's code.

Adjacent literals are joined first, as the compiler joins them, so a conversion split across
two literals is still one conversion. Comments are not read. The message of a _Static_assert
is never formatted and is not read either ("100 % fits" would otherwise be a "% f").

Prints file:line: <finding> for each one, sorted by file and line, and exits 1 if there is
any, else 0. Exits 2 if a translation unit cannot be preprocessed.
Uses the standard library only.
"""
import argparse
import concurrent.futures
import json
import os
import re
import shlex
import subprocess
import sys

# C11 7.21.6.1: % [flags] [width] [.precision] [length] conversion. "%%" is a literal %.
CONVERSION = re.compile(
    r"%(?P<flags>[-+ #0]*)(?P<width>\*|[0-9]+)?(?:\.(?:\*|[0-9]+)?)?"
    r"(?P<length>hh|h|ll|l|j|z|t|L)?(?P<conversion>[diouxXaAeEfFgGcspn%])")
UNSUPPORTED_LENGTHS = {"hh", "ll", "j", "z", "t", "L"}
FLOATING = set("aAeEfFgG")
# The <inttypes.h> macros of the last rule, by the width each is for.
NARROW_MACRO = re.compile(r"^(?:PRI|SCN)[diouxX](?:8|LEAST8|FAST8)$")
WIDE_MACRO = re.compile(r"^(?:PRI|SCN)[diouxX](?:64|LEAST64|FAST64|MAX)$")

TOKEN = re.compile(
    r"""(?P<comment>/\*.*?\*/|//[^\n]*)
      | (?P<string>(?:u8|u|U|L)?"(?:\\.|[^"\\\n])*")
      | (?P<char>(?:u8|u|U|L)?'(?:\\.|[^'\\\n])*')
      | (?P<identifier>[A-Za-z_][A-Za-z0-9_]*)
      | (?P<punct>[(),])
      | (?P<space>\s+)
      | (?P<other>.)""",
    re.DOTALL | re.VERBOSE)


def literal_text(token: str) -> str:
    """The characters between the quotes, escapes left as written (no format uses one)."""
    return token[token.index('"') + 1:-1]


def findings_in(text: str, by_name: bool = True) -> list:
    """(line, message) for every conversion nano lacks, and with by_name every macro."""
    found = []
    line = 1
    # A run of adjacent string literals, joined: its text, and where each literal's part of it
    # starts, with that literal's line. Comments and white space between two literals do not
    # end a run.
    run_text, run_starts = None, []
    # Inside _Static_assert( ... ): the depth of parentheses there, and whether the top-level
    # comma before the message has been passed.
    assert_depth, assert_message, pending_assert = 0, False, False

    def line_at(offset: int) -> int:
        return [start_line for start, start_line in run_starts if start <= offset][-1]

    def end_run() -> None:
        nonlocal run_text
        if run_text is None:
            return
        for conversion in CONVERSION.finditer(run_text):
            spec, length = conversion.group(0), conversion.group("length")
            if conversion.group("conversion") == "%":
                continue
            if length in UNSUPPORTED_LENGTHS:
                found.append((line_at(conversion.start()),
                              f"'{spec}': newlib-nano has no '{length}' length modifier"))
            elif conversion.group("conversion") in FLOATING:
                found.append((line_at(conversion.start()),
                              f"'{spec}': newlib-nano prints no floating point"))
        run_text = None

    for match in TOKEN.finditer(text):
        kind, token = match.lastgroup, match.group(0)
        if kind == "string":
            if not (assert_depth == 1 and assert_message):
                if run_text is None:
                    run_text, run_starts = "", []
                run_starts.append((len(run_text), line))
                run_text += literal_text(token)
        elif kind not in ("comment", "space"):
            end_run()
            if not by_name or kind != "identifier":
                pass
            elif NARROW_MACRO.match(token):
                found.append((line, f"{token}: an 8-bit conversion, which a C library may "
                                    "define with the 'hh' that newlib-nano lacks"))
            elif WIDE_MACRO.match(token):
                found.append((line, f"{token}: a 64-bit or intmax_t conversion, which "
                                    "newlib-nano lacks"))
            if token == "(" and pending_assert and assert_depth == 0:
                assert_depth, assert_message = 1, False
            elif token == "(" and assert_depth > 0:
                assert_depth += 1
            elif token == ")" and assert_depth > 0:
                assert_depth -= 1
            elif token == "," and assert_depth == 1:
                assert_message = True
            pending_assert = kind == "identifier" and token in ("_Static_assert", "static_assert")
        line += token.count("\n")
    end_run()
    return found


# A line marker of gcc's preprocessed output: # <line> "<file>" [<flag> ...]
LINE_MARKER = re.compile(r'^# (?P<line>[0-9]+) "(?P<file>(?:\\.|[^"\\])*)"')
# Options of a compile command that name or make its output. Kept with -E, they would write the
# preprocessed text over the build's object, or the build's dependency file again.
DROPPED_WITH_ARGUMENT = ("-o", "-MF", "-MT", "-MQ")
DROPPED = ("-c", "-MD", "-MMD")


def preprocess_arguments(entry: dict) -> list:
    """The compile command of a database entry, made to write the preprocessed unit to stdout."""
    arguments = entry["arguments"] if "arguments" in entry else shlex.split(entry["command"])
    kept, skip = [], False
    for argument in arguments:
        if skip:
            skip = False
        elif argument in DROPPED_WITH_ARGUMENT:
            skip = True
        elif argument not in DROPPED and not argument.startswith(DROPPED_WITH_ARGUMENT):
            kept.append(argument)
    return kept[:1] + ["-E"] + kept[1:]


def preprocessed_findings(entry: dict, root: str) -> list:
    """(file, line, message) for the conversions nano lacks in a unit, as gcc -E expands it."""
    directory = entry.get("directory", ".")
    result = subprocess.run(preprocess_arguments(entry), cwd=directory, capture_output=True,
                            text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{entry['file']}: its compile command with -E failed:\n"
                           f"{result.stderr.strip()}")
    # The line markers become empty lines, so that the lines of the text that is read are the
    # lines of the output, and origin says where each one came from.
    text_lines, origin = [], []
    source, source_line = entry["file"], 1
    for output_line in result.stdout.split("\n"):
        marker = LINE_MARKER.match(output_line)
        if marker:
            source = re.sub(r"\\(.)", r"\1", marker.group("file"))
            source_line = int(marker.group("line"))
            text_lines.append("")
            origin.append(None)
        else:
            text_lines.append(output_line)
            origin.append((source, source_line))
            source_line += 1
    third_party = os.path.join(root, "third_party") + os.sep
    found = []
    for line, message in findings_in("\n".join(text_lines), by_name=False):
        where = origin[line - 1]
        if where is None or where[0].startswith("<"):  # <built-in>, <command-line>
            continue
        path = os.path.normpath(os.path.join(directory, where[0]))
        if path.startswith(root + os.sep) and not path.startswith(third_party):
            found.append((path, where[1], message))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--compile-db", help="a compile_commands.json whose units to preprocess")
    parser.add_argument("--root", help="the project: findings of preprocessed units under it")
    parser.add_argument("files", nargs="*", help="source files to read as written")
    options = parser.parse_args()
    if not options.files and not options.compile_db:
        parser.error("nothing to check: give files, --compile-db, or both")
    if options.compile_db and not options.root:
        parser.error("--compile-db needs --root")

    found = set()
    for path in options.files:
        with open(path, encoding="utf-8") as handle:
            for line, message in findings_in(handle.read()):
                found.add((os.path.normpath(os.path.abspath(path)), line, message))
    units = 0
    if options.compile_db:
        with open(options.compile_db, encoding="utf-8") as handle:
            entries = json.load(handle)
        units = len(entries)
        root = os.path.normpath(os.path.abspath(options.root))
        with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 1) as pool:
            try:
                for unit_findings in pool.map(lambda e: preprocessed_findings(e, root), entries):
                    found.update(unit_findings)
            except RuntimeError as error:
                print(f"format_check_nano: {error}", file=sys.stderr)
                return 2

    # A header is read once for each unit that includes it, a finding is printed once; a line
    # can still have two, one of the source text and one of the preprocessed text.
    for path, line, message in sorted(found):
        print(f"{path}:{line}: {message}")
    if found:
        print(f"format_check_nano: {len(found)} conversion(s) that newlib-nano does not have")
        return 1
    print(f"format_check_nano: {len(options.files)} files and {units} preprocessed translation "
          "units, no conversion that newlib-nano lacks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
