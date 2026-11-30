#!/usr/bin/env python3
"""Write a compile database that only contains the project's own translation units.

    filter_compile_db.py [--plain-includes] [--cross] [--retarget <file>]
                         <compile_commands.json> <output dir> <repo root> <dir> [<dir> ...]

The static analysers are pointed at the output directory. Third-party sources (the FreeRTOS
kernel, Unity) are compiled by the same build but must not be analysed, and the simplest
reliable way to keep them out is to not list them.

--plain-includes rewrites -isystem to -I. The build marks third-party include directories as
system directories so their headers raise no compiler warnings, but cppcheck does not search
system directories at all: without this option it would not see the FreeRTOS headers, and
every kernel macro and function would be unknown to it.

--cross rewrites entries made for a gcc cross compiler (the cm3 build's arm-none-eabi-gcc)
into entries that clang-tidy reads the way that compiler sees the code. clang guesses the
target from the compiler's name and stops there; the rest has to be said, and is asked of the
compiler itself (see cross_arguments below for each part and the reason for it).

--retarget <file> writes a database with a single entry: the compile command of the first
unit that was kept, with <file> in place of that unit's source. The analysers' self-test uses
it to analyse a file that no build compiles with exactly the flags of project code.

Uses the standard library only.
"""
import json
import os
import shlex
import subprocess
import sys

# Options of a cross compile command that decide what the compiler targets and which C library
# it uses: the probes of the compiler below are run with them, so that they answer for the
# CPU and the library the project is built for.
TARGET_OPTION_PREFIXES = ("-mcpu=", "-march=", "-mfloat-abi=", "-mfpu=", "-mabi=", "--specs=")
TARGET_OPTIONS = ("-mthumb", "-marm")


def plain_includes(entry: dict) -> None:
    if "command" in entry:
        entry["command"] = entry["command"].replace(" -isystem ", " -I")
    if "arguments" in entry:
        rewritten = []
        make_plain = False
        for argument in entry["arguments"]:
            if argument == "-isystem":
                make_plain = True
                continue
            rewritten.append("-I" + argument if make_plain else argument)
            make_plain = False
        entry["arguments"] = rewritten


def retarget(entry: dict, new_file: str) -> dict:
    old_file = entry["file"]
    entry = dict(entry, file=new_file)
    if "command" in entry:
        entry["command"] = entry["command"].replace(old_file, new_file)
    if "arguments" in entry:
        entry["arguments"] = [new_file if a == old_file else a for a in entry["arguments"]]
    return entry


def run_compiler(arguments: list) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, capture_output=True, text=True, check=True)


_cross_cache: dict = {}


def cross_arguments(compiler: str, target_options: tuple) -> list:
    """The clang options that make clang see a translation unit as <compiler> does.

    - --target: clang infers the architecture from a name such as arm-none-eabi-gcc, but the
      triple is the compiler's own answer (-dumpmachine).
    - The C library's headers. gcc finds newlib by itself, and --specs=nano.specs puts
      newlib-nano's newlib.h in front of it; clang knows neither, and --specs is no clang
      option (unused, it is an error under clang-diagnostic-*). Every directory of gcc's own
      search list that is not gcc's (its include and include-fixed hold the compiler's headers,
      stddef.h, stdint.h, stdatomic.h, for which clang has its own) is given to clang in gcc's
      order, after clang's headers, as gcc has them after its own (-idirafter). -nostdlibinc
      keeps clang from adding a C library of its choice.
    - gcc's types. For arm-none-eabi gcc makes int32_t and uint32_t long types and an enum as
      small as its values (__ARM_SIZEOF_MINIMAL_ENUM 1, the variable-size enums of the AAPCS);
      clang makes them int types and every enum 4 bytes. Sizes and signedness agree, but an
      analysis of 4-byte enums would not be one of the code as built (bug 013 was a small enum
      read as an int). Each __*_TYPE__ macro of gcc replaces clang's (-U, then -D: newlib's
      headers build the fixed-width types from them), and -fshort-enums is added when gcc's
      enums are small.
    - -include stdint.h. clang's stdatomic.h includes the C library's in a hosted build, and
      newlib's uses int_least8_t and the other <stdint.h> types without including <stdint.h>
      (lib/ring and lib/wdgm stop in newlib's header without this). -ffreestanding would avoid
      newlib's header as well, but would make the code unhosted, as gcc does not see it.
    """
    key = (compiler, target_options)
    if key in _cross_cache:
        return _cross_cache[key]
    probe = [compiler, *target_options]
    triple = run_compiler([*probe, "-dumpmachine"]).stdout.strip()

    own_dir = os.path.dirname(
        os.path.realpath(run_compiler([compiler, "-print-file-name=include"]).stdout.strip()))
    search = run_compiler([*probe, "-E", "-v", "-x", "c", os.devnull]).stderr.splitlines()
    begin = search.index("#include <...> search starts here:") + 1
    end = search.index("End of search list.")
    library_dirs = []
    for line in search[begin:end]:
        directory = os.path.realpath(line.strip())
        if not (directory + os.sep).startswith(own_dir + os.sep):
            library_dirs.append(directory)
    if not library_dirs:
        raise RuntimeError(f"{compiler} {' '.join(target_options)}: no C library headers found")

    result = [f"--target={triple}", "-nostdlibinc"]
    for directory in library_dirs:
        result += ["-idirafter", directory]
    macros = run_compiler([*probe, "-dM", "-E", "-x", "c", os.devnull]).stdout.splitlines()
    for line in macros:
        parts = line.split(" ", 2)
        if len(parts) == 3 and parts[1].startswith("__") and parts[1].endswith("_TYPE__"):
            result += [f"-U{parts[1]}", f"-D{parts[1]}={parts[2]}"]
        if line == "#define __ARM_SIZEOF_MINIMAL_ENUM 1":
            result.append("-fshort-enums")
    result += ["-include", "stdint.h"]
    _cross_cache[key] = result
    return result


def cross(entry: dict) -> None:
    if "arguments" in entry:
        arguments = list(entry["arguments"])
    else:
        arguments = shlex.split(entry.pop("command"))
    compiler, rest = arguments[0], arguments[1:]
    target_options = tuple(
        a for a in rest if a in TARGET_OPTIONS or a.startswith(TARGET_OPTION_PREFIXES))
    kept = [a for a in rest if not a.startswith("--specs=")]
    entry["arguments"] = [compiler, *cross_arguments(compiler, target_options), *kept]


def main() -> int:
    args = sys.argv[1:]
    want_plain = False
    want_cross = False
    new_file = None
    while args and args[0].startswith("--"):
        if args[0] == "--plain-includes":
            want_plain = True
            args = args[1:]
        elif args[0] == "--cross":
            want_cross = True
            args = args[1:]
        elif args[0] == "--retarget" and len(args) >= 2:
            new_file = os.path.realpath(args[1])
            args = args[2:]
        else:
            print(__doc__, file=sys.stderr)
            return 2

    if len(args) < 4:
        print(__doc__, file=sys.stderr)
        return 2

    source_db, out_dir, root = args[0], args[1], os.path.realpath(args[2])
    keep_dirs = [os.path.join(root, d) + os.sep for d in args[3:]]

    with open(source_db, encoding="utf-8") as handle:
        entries = json.load(handle)

    kept = []
    for entry in entries:
        path = entry["file"]
        if not os.path.isabs(path):
            path = os.path.join(entry["directory"], path)
        path = os.path.realpath(path)
        if any(path.startswith(d) for d in keep_dirs):
            if want_plain:
                plain_includes(entry)
            if want_cross:
                cross(entry)
            kept.append(entry)

    if not kept:
        print("filter_compile_db: no project translation unit matched", file=sys.stderr)
        return 1

    if new_file is not None:
        kept = [retarget(kept[0], new_file)]

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "compile_commands.json"), "w", encoding="utf-8") as handle:
        json.dump(kept, handle, indent=1)

    if new_file is None:
        print(f"filter_compile_db: kept {len(kept)} of {len(entries)} translation units")
    return 0


if __name__ == "__main__":
    sys.exit(main())
