#!/usr/bin/env python3
"""Run one test program for the Cortex-M3 in QEMU's mps2-an385 and report how it ended.

    python3 tools/cm3_run.py [--timeout SECONDS] [--expect-status N [--expect-verdict V]]
                             [--log-suffix S] <program.elf>

CTest's emulator for the cm3 build (CMAKE_CROSSCOMPILING_EMULATOR in
cmake/toolchain-arm-none-eabi.cmake): CTest starts every test program of that build through
this script. The program is linked with tests/cm3's runtime, which reaches QEMU through
semihosting: its output appears on QEMU's standard output and standard error, and main()'s
return value becomes QEMU's exit status.

The program's output is passed through, and the script exits with the program's status, so
that CTest sees a pass or a failure as it would on the host. On top of that it reports, each
with a verdict line "cm3_run: <program>: ...":

  - a fault: the runtime's FATAL line, with CFSR decoded and the stacked PC and LR (or, on a
    stack overflow, the return address above the guard) as function and file:line, from
    arm-none-eabi-addr2line. Status: the program's (70).
  - a hang: after the timeout (default 240 s, or FCN_CM3_TIMEOUT, or --timeout) the script stops
    the CPU over QMP, reads PC and LR and names their functions. Status 124, as timeout(1).
  - a lockup: a fault the CPU cannot take (one inside a fault handler, or with FAULTMASK set)
    makes QEMU abort. Status 134 (128 + SIGABRT), as a shell reports it.
  - an end without the runtime's last line "cm3: exit status N", as a reset would cause (QEMU
    runs with -no-reboot, so a reset ends it with status 0): status 1.

--expect-status N turns the verdict around for the runner's own tests: the script exits 0 if
the program ended as --expect-verdict V names (default "exit", through the runtime's exit
line; or "fault", "timeout", "lockup") and with status N, 1 otherwise. The planted defects'
tests use it to pin the status, which a test that only matches the report cannot do: CTest
ignores the status of a test with PASS_REGULAR_EXPRESSION, so a runner that reported a fault
and then exited 0 would still pass it, and with it every unit test that faults.

If FCN_CM3_LOG_DIR is set, a copy of everything printed, preceded by the QEMU command line, is
written to <FCN_CM3_LOG_DIR>/<program>.log (<program>.expect-V-N.log with --expect-status;
--log-suffix S adds S before ".log", for a test that runs a program another test runs too).

QEMU is not cycle-accurate: nothing this script prints is a measure of the program's speed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

QEMU = "qemu-system-arm"
ADDR2LINE = "arm-none-eabi-addr2line"
# The slowest unit program took about 33 s on the laptop with every core busy; CI's runners
# are not measured, so the default leaves a wide margin. A hang test sets its own short one.
DEFAULT_TIMEOUT_S = 240.0
TIMEOUT_STATUS = 124
LOCKUP_STATUS = 134
FAULT_STATUS = 70  # tests/cm3/unit_runtime.c FAULT_EXIT_STATUS
# The ends --expect-verdict can name. run() can also return "error", "signal", "no-exit" and
# "mismatch", which no test plants.
EXPECTABLE_VERDICTS = ("exit", "fault", "timeout", "lockup")

# CFSR (ARMv7-M): MemManage bits 0-7, BusFault bits 8-15, UsageFault bits 16-31.
CFSR_BITS = {
    0: "IACCVIOL",
    1: "DACCVIOL",
    3: "MUNSTKERR",
    4: "MSTKERR",
    7: "MMARVALID",
    8: "IBUSERR",
    9: "PRECISERR",
    10: "IMPRECISERR",
    11: "UNSTKERR",
    12: "STKERR",
    15: "BFARVALID",
    16: "UNDEFINSTR",
    17: "INVSTATE",
    18: "INVPC",
    19: "NOCP",
    24: "UNALIGNED",
    25: "DIVBYZERO",
}
HFSR_BITS = {1: "VECTTBL", 30: "FORCED", 31: "DEBUGEVT"}

EXIT_LINE = re.compile(r"^cm3: exit status (-?\d+)\s*$")
FATAL_LINE = re.compile(r"^FATAL (?P<name>[A-Za-z ]+?)(?: 0x[0-9a-f]+)?: (?P<rest>.*)$")


class Report:
    """Everything the runner prints goes through here, so that the log file gets it too."""

    def __init__(self, log_path: Path | None):
        self.log = open(log_path, "w", encoding="utf-8", errors="replace") if log_path else None
        self.lock = threading.Lock()

    def write(self, text: str) -> None:
        with self.lock:
            sys.stdout.write(text)
            sys.stdout.flush()
            if self.log:
                self.log.write(text)
                self.log.flush()

    def line(self, text: str) -> None:
        self.write(f"cm3_run: {text}\n")

    def close(self) -> None:
        if self.log:
            self.log.close()


def bit_names(value: int, names: dict[int, str]) -> str:
    found = [name for bit, name in sorted(names.items()) if value & (1 << bit)]
    return " ".join(found) if found else "no bits"


def where(elf: str, address: int) -> str:
    """'function at file:line' for an address in the program, inlined callers included."""
    try:
        out = subprocess.run(
            [ADDR2LINE, "-f", "-i", "-p", "-e", elf, f"0x{address:x}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"? ({ADDR2LINE}: {error})"
    return " | ".join(out.splitlines()) if out else "?"


def code_address(value: int, is_return: bool) -> int:
    """The address to look up: without the Thumb bit, and for a return address, inside the call
    instruction that put it there rather than at the instruction after it."""
    address = value & ~1
    return address - 2 if is_return and address >= 2 else address


def field(rest: str, name: str) -> int | None:
    match = re.search(rf"\b{name} 0x([0-9a-f]+)", rest)
    return int(match.group(1), 16) if match else None


def report_fault(report: Report, elf: str, line: str) -> None:
    match = FATAL_LINE.match(line)
    if not match:
        report.line(f"FATAL line not understood: {line.strip()}")
        return
    name, rest = match.group("name"), match.group("rest")
    cfsr = field(rest, "cfsr") or 0
    hfsr = field(rest, "hfsr") or 0
    detail = f"CFSR 0x{cfsr:08x} {bit_names(cfsr, CFSR_BITS)}, HFSR 0x{hfsr:08x} {bit_names(hfsr, HFSR_BITS)}"
    if cfsr & (1 << 7):
        detail += f", MMFAR 0x{field(rest, 'mmfar') or 0:08x}"
    if cfsr & (1 << 15):
        detail += f", BFAR 0x{field(rest, 'bfar') or 0:08x}"
    report.line(f"FATAL {name}: {detail}")
    pc, lr = field(rest, "pc"), field(rest, "lr")
    if pc is not None:
        report.line(f"  pc 0x{pc:08x}: {where(elf, code_address(pc, False))}")
    if lr is not None:
        report.line(f"  lr 0x{lr:08x}: {where(elf, code_address(lr, True))}")
    if "frame was not stacked" in rest:
        report.line("  the CPU could not stack the exception frame, so the PC and LR are lost")
    if "in the main stack's guard" in rest:
        report.line(f"  sp 0x{field(rest, 'sp') or 0:08x} is in the guard below the main stack: "
                    "a STACK OVERFLOW")
        above = field(rest, "return address above the guard")
        if above:
            report.line(f"  return address above the guard 0x{above:08x}: "
                        f"{where(elf, code_address(above, True))}")
        else:
            report.line("  no return address into the program above the guard")


def qmp_registers(path: str) -> tuple[dict[str, int], str]:
    """Stop the CPU and read its registers through QMP's human monitor bridge."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect(path)
        stream = sock.makefile("rw", encoding="utf-8")
        stream.readline()  # the greeting
        reply: dict = {}
        for command in (
            {"execute": "qmp_capabilities"},
            {"execute": "stop"},
            {"execute": "human-monitor-command", "arguments": {"command-line": "info registers"}},
        ):
            stream.write(json.dumps(command) + "\n")
            stream.flush()
            while True:  # skip asynchronous events until the command's reply
                reply = json.loads(stream.readline())
                if "return" in reply or "error" in reply:
                    break
        text = reply.get("return", "") if isinstance(reply.get("return"), str) else str(reply)
    registers = {name: int(value, 16) for name, value in re.findall(r"\b(R\d\d)=([0-9a-f]{8})", text)}
    return registers, text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--timeout", type=float,
                        default=float(os.environ.get("FCN_CM3_TIMEOUT", DEFAULT_TIMEOUT_S)))
    parser.add_argument("--expect-status", type=int, default=None)
    parser.add_argument("--expect-verdict", choices=EXPECTABLE_VERDICTS, default="exit")
    parser.add_argument("--log-suffix", default="")
    parser.add_argument("elf")
    args = parser.parse_args()

    elf = args.elf
    program = Path(elf).name
    log_dir = os.environ.get("FCN_CM3_LOG_DIR")
    log_path = None
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        # The runner's own tests run a program that other tests run as well, at the same time:
        # each needs a log of its own.
        suffix = ("" if args.expect_status is None
                  else f".expect-{args.expect_verdict}-{args.expect_status}") + args.log_suffix
        log_path = Path(log_dir) / f"{program}{suffix}.log"
    report = Report(log_path)
    status, verdict = run(report, elf, args.timeout)
    if args.expect_status is not None:
        ok = verdict == args.expect_verdict and status == args.expect_status
        report.line(f"{program}: expected {args.expect_verdict}, status {args.expect_status}; "
                    f"got {verdict}, status {status}: {'passed' if ok else 'FAILED'}")
        report.close()
        return 0 if ok else 1
    report.close()
    return status


def run(report: Report, elf: str, timeout: float) -> tuple[int, str]:
    """Run the program; return (exit status for CTest, how it ended)."""
    program = Path(elf).name
    if not Path(elf).is_file():
        report.line(f"{program}: FAILED: no such program {elf}")
        return 1, "error"
    with tempfile.TemporaryDirectory(prefix="cm3_run.") as tmp:
        qmp = os.path.join(tmp, "qmp")
        command = [
            QEMU, "-M", "mps2-an385", "-display", "none", "-monitor", "none", "-serial", "null",
            "-semihosting-config", "enable=on,target=native",
            "-qmp", f"unix:{qmp},server=on,wait=off",
            "-no-reboot", "-kernel", elf,
        ]
        if report.log:
            report.log.write("$ " + " ".join(command) + "\n")
        try:
            proc = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, errors="replace", preexec_fn=_child_setup,
            )
        except OSError as error:
            report.line(f"{program}: FAILED: cannot start {QEMU}: {error}")
            return 1, "error"

        lines: list[str] = []

        def pump() -> None:
            assert proc.stdout is not None
            for text in proc.stdout:
                lines.append(text)
                report.write(text)

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        try:
            qemu_status = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return report_timeout(report, elf, qmp, proc, reader, timeout)
        reader.join(timeout=10)

    fatal = [text for text in lines if text.startswith("FATAL ")]
    exits = [int(m.group(1)) for m in (EXIT_LINE.match(text) for text in lines) if m]
    if any("Lockup" in text for text in lines) or qemu_status in (LOCKUP_STATUS, -signal.SIGABRT):
        lockup = [text.strip() for text in lines if "Lockup" in text]
        report.line(f"LOCKUP: the CPU took a fault it could not handle"
                    f"{': ' + lockup[0] if lockup else ''}")
        report.line(f"{program}: FAILED: lockup, status {LOCKUP_STATUS}")
        return LOCKUP_STATUS, "lockup"
    if qemu_status < 0:
        status = 128 - qemu_status
        report.line(f"{program}: FAILED: QEMU ended by signal {-qemu_status}, status {status}")
        return status, "signal"
    if fatal:
        for text in fatal:
            report_fault(report, elf, text)
        status = qemu_status if qemu_status != 0 else FAULT_STATUS
        report.line(f"{program}: FAILED: fault, status {status}")
        return status, "fault"
    if not exits:
        report.line(f"{program}: FAILED: QEMU ended with status {qemu_status} without the runtime's "
                    "'cm3: exit status' line (a reset, or QEMU itself failed)")
        return qemu_status if qemu_status != 0 else 1, "no-exit"
    if exits[-1] != qemu_status:
        report.line(f"{program}: FAILED: main() returned {exits[-1]} but QEMU exited with "
                    f"{qemu_status}: the exit status did not pass through")
        return 1, "mismatch"
    if qemu_status == 0:
        report.line(f"{program}: passed, status 0")
    else:
        report.line(f"{program}: FAILED: status {qemu_status}")
    return qemu_status, "exit"


def report_timeout(report: Report, elf: str, qmp: str, proc: subprocess.Popen,
                   reader: threading.Thread, timeout: float) -> tuple[int, str]:
    program = Path(elf).name
    try:
        registers, text = qmp_registers(qmp)
    except (OSError, ValueError) as error:
        registers, text = {}, str(error)
    proc.kill()
    proc.wait()
    reader.join(timeout=10)
    pc, lr = registers.get("R15"), registers.get("R14")
    if pc is None:
        report.line(f"TIMEOUT after {timeout:.0f} s: the PC could not be read ({text.strip()})")
    else:
        report.line(f"TIMEOUT after {timeout:.0f} s: pc 0x{pc:08x}: {where(elf, code_address(pc, False))}")
        if lr is not None:
            report.line(f"  lr 0x{lr:08x}: {where(elf, code_address(lr, True))}")
    report.line(f"{program}: FAILED: timeout, status {TIMEOUT_STATUS}")
    return TIMEOUT_STATUS, "timeout"


def _child_setup() -> None:
    """In QEMU's process: no core dump when a lockup aborts it, and an end when this script
    ends, so that a runner killed by CTest leaves no QEMU behind.

    The core limit is 1 byte, not 0: Linux ignores the limit when the core pattern is a pipe
    to a crash handler (as on WSL and with apport), except for the value 1, at which it never
    dumps. A dump to a file needs at least a page, so 1 stops that as well."""
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (1, 1))
    except (ImportError, OSError, ValueError):
        pass
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
    except (OSError, AttributeError):
        pass


if __name__ == "__main__":
    sys.exit(main())
