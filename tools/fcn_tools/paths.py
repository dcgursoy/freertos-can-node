"""Where the repository, its build trees and its binaries are.

The build root follows the same rule as the shell scripts: FCN_BUILD_ROOT if set, otherwise
<repo>/build. A binary can be overridden explicitly with FCN_NODE / FCN_SELFTEST.
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def build_root() -> Path:
    return Path(os.environ.get("FCN_BUILD_ROOT", REPO_ROOT / "build"))


def node_binary(preset: str = "release") -> Path:
    override = os.environ.get("FCN_NODE")
    return Path(override) if override else build_root() / preset / "bin" / "fcn_node"


def boot_binary(preset: str = "release") -> Path:
    """fcn_boot, the bootloader of the host build (platform/posix/boot_main.c); FCN_BOOT
    overrides it, as FCN_NODE does the node."""
    override = os.environ.get("FCN_BOOT")
    return Path(override) if override else build_root() / preset / "bin" / "fcn_boot"


def flash_tool_binary(preset: str = "release") -> Path:
    """fcn_flash, the flash tool (platform/posix/flash_tool.c); FCN_FLASH_TOOL overrides it."""
    override = os.environ.get("FCN_FLASH_TOOL")
    return Path(override) if override else build_root() / preset / "bin" / "fcn_flash"


def tool_binary(name: str, preset: str = "release") -> Path:
    """A program of tests/tools/, for example "can_bits_cli": the build puts them next to the
    node. They exist only to be run from a build tree by the tests, so there is no override."""
    return build_root() / preset / "bin" / name


def platform_test_binary(name: str, preset: str = "release") -> Path:
    """A self-test program of tests/platform other than plat_selftest, for example
    "wdg_selftest". Like tool_binary(), only ever run from a build tree, so no override."""
    return build_root() / preset / "tests" / "platform" / name


def selftest_binary(preset: str = "release") -> Path:
    override = os.environ.get("FCN_SELFTEST")
    if override:
        return Path(override)
    return build_root() / preset / "tests" / "platform" / "plat_selftest"


def cm3_boot_binary() -> Path:
    """fcn_boot_cm3.elf, the Cortex-M3 bootloader of the cm3 build (platform/cm3), the program
    QEMU loads with -kernel; FCN_BOOT_CM3 overrides it."""
    override = os.environ.get("FCN_BOOT_CM3")
    if override:
        return Path(override)
    return build_root() / "cm3" / "platform" / "cm3" / "fcn_boot_cm3.elf"


def cm3_fault_boot_binary(fault: str) -> Path:
    """A fault-injection bootloader of the cm3 build (tests/cm3/CMakeLists.txt): `fault`
    no_select_table or slot_write. For the target tests only."""
    return build_root() / "cm3" / "test-boot" / f"fcn_boot_cm3_fault_{fault}.elf"


def cm3_rtos_selftest_binary() -> Path:
    """The FreeRTOS self-test of the cm3 build (tests/cm3/rtos_selftest.c): a program at 0x0
    that QEMU loads in place of the bootloader. For the target tests only."""
    return build_root() / "cm3" / "test-boot" / "fcn_rtos_selftest_cm3.elf"


def cm3_can_selftest_binary() -> Path:
    """The CAN controller's own test of the cm3 build (tests/cm3/can_selftest.c): a program at 0x0
    that QEMU loads in place of the bootloader. For the target tests only."""
    return build_root() / "cm3" / "test-boot" / "fcn_can_selftest_cm3.elf"


def cm3_payload(kind: str, slot: str, suffix: str = ".bin") -> Path:
    """A test payload of the cm3 build (tests/cm3/payload): `kind` good, reset, fault, hang,
    nmihang or loop (bench/target.py's QEMU figure), linked for `slot` "a" or "b"; ".bin" the
    raw payload to pack, ".elf" the program."""
    return build_root() / "cm3" / "payloads" / f"payload_{kind}_{slot}{suffix}"


def cm3_node(slot: str, suffix: str = ".bin") -> Path:
    """The node of the cm3 build (platform/cm3/node_main_cm3.c), linked for `slot` "a" or "b":
    ".bin" the raw payload to pack for mps2-an385, ".elf" the program (its symbols, its build
    id)."""
    return build_root() / "cm3" / "node" / f"fcn_node_cm3_{slot}{suffix}"


def cm3_fault_node(fault: str, suffix: str = ".bin") -> Path:
    """A fault-injection variant of node A of the cm3 build (tests/cm3/CMakeLists.txt): `fault`
    rx_clear_late; ".bin" the raw payload to pack, ".elf" the program. For the target tests
    only."""
    return build_root() / "cm3" / "test-node" / f"fcn_node_cm3_fault_{fault}_a{suffix}"


def results_dir() -> Path:
    return REPO_ROOT / "results"
