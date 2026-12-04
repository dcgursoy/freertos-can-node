"""The boot scenarios of the Cortex-M3 build (docs/target.md, How the target tests run), with the
test payloads of tests/cm3/payload in the slots of QEMU's mps2-an385.

Each test is one board (conftest.TargetBoard): a flash file made with the flash tool (factory and
stage with --target mps2-an385, which runs the vector-table check itself) or written raw for the
images the flash tool refuses, then one or more power-ons of QEMU with the bootloader. A test
asserts what the console and the flash file show afterwards, never how long anything took. After
every scenario fcn_tools.flash.describe() and `fcn_flash info` must read the flash file alike.

The last part runs the fault-injection bootloaders (tests/cm3/CMakeLists.txt) instead, to reach
the bootloader's answer to a failed check before the jump (step 7 of docs/target.md's Boot and
jump), which the real one never meets.
"""
from __future__ import annotations

import re
import struct

import pytest

from fcn_tools import flash as flash_format
from fcn_tools import image as image_format

pytestmark = [pytest.mark.target, pytest.mark.timeout(600)]

SLOT_A, SLOT_B = 0, 1
PAYLOAD = image_format.HEADER_SIZE  # the payload's offset in its slot
CELL = 0x2001FF00

RUNNING = r"payload good: running"
HALTED = "boot: halted until a power-off"
#: Where a start that should halt ends, or, if the bootloader jumps after all, where it fails
#: at once rather than at the run's timeout.
HALTED_OR_JUMPED = rf"{HALTED}|boot: jump: slot"
STACK_PEAK = re.compile(r"boot: stack peak (\d+) of 8192 bytes")


def starts(console: str, cause: str) -> int:
    """How many starts of the bootloader report reset cause `cause`."""
    return len(re.findall(rf"fcn_boot \S+ starting: reset cause {cause}\b", console))


def assert_stack_peaks(console: str) -> None:
    """Every start of the bootloader reports its stack peak, inside its 8 KiB."""
    peaks = [int(n) for n in STACK_PEAK.findall(console)]
    assert peaks, "the bootloader printed no stack peak"
    assert all(0 < peak < 8192 for peak in peaks), peaks


def states(board) -> list[str]:
    return [slot["state"] for slot in board.readings_agree()["slots"]]


def repacked(board, kind: str, slot: str, word: int, value, version: str = "1.0.0") -> bytes:
    """The payload of `kind` for `slot` with vector-table word `word` changed by `value` (a
    function of the old word), packed again: a valid header and digest, a table the bootloader
    must refuse."""
    raw = bytearray(board.payload(kind, slot))
    old = struct.unpack_from("<I", raw, word * 4)[0]
    struct.pack_into("<I", raw, word * 4, value(old))
    return board.pack(bytes(raw), version)


# ------------------------------------------------------------------------- images that start


def test_factory_adopt_of_payload_good_a_then_an_ordinary_start(board):
    board.factory_state({SLOT_A: board.image("good", "a")})

    console = board.power_on(RUNNING)
    assert "select: adopted the image in slot A as the confirmed one (factory state)" in console
    jump = re.search(r"jump: slot A at 0x002000, payload (\d+) bytes, table 0x21002100, "
                     r"stack 0x2001ff00, reset 0x([0-9a-f]{8})", console)
    assert jump, console
    assert int(jump[1]) == len(board.payload("good", "a"))
    reset = int(jump[2], 16)
    assert reset & 1 and 0x21002100 + 192 <= reset - 1 < 0x21002100 + int(jump[1])
    assert "jump: flash not written since the validation (the write guard refused 0)" in console
    # The state the bootloader hands over: as from a reset, but VTOR and the stack.
    assert ("payload good (linked for slot A): entry VTOR 0x21002100 MSP 0x2001ff00 PRIMASK 0 "
            "CONTROL 0") in console
    assert ("payload good: hand-off slot A confirmed attempt 0, image 1.0.0, event adopt; "
            "reset cause POWER_ON") in console
    assert_stack_peaks(console)
    reading = board.readings_agree()
    assert (reading["metadata"]["event"], states(board)) == ("adopt", ["confirmed", "empty"])

    console = board.power_on(RUNNING)
    assert ("payload good: hand-off slot A confirmed attempt 0, image 1.0.0, event none; "
            "reset cause POWER_ON") in console
    assert_stack_peaks(console)
    assert states(board) == ["confirmed", "empty"]


def test_payload_good_b_staged_runs_as_a_trial_confirms_and_then_boots_confirmed(board):
    assert board.factory(board.image("good", "a"))["event"] == "adopt"
    staged = board.stage(board.image("good", "b", "1.1.0"))
    assert (staged["target"], staged["slot"]) == ("mps2-an385", "B")
    assert states(board) == ["confirmed", "trial"]

    console = board.power_on(r"payload good: confirmed slot B: \w+")
    assert "select: slot B as a trial, attempt 1 of 3, image 1.1.0" in console
    assert ("payload good (linked for slot B): entry VTOR 0x21102100 MSP 0x2001ff00 PRIMASK 0 "
            "CONTROL 0") in console
    assert "payload good: hand-off slot B trial attempt 1, image 1.1.0" in console
    assert "payload good: confirmed slot B: ok" in console
    assert_stack_peaks(console)
    reading = board.readings_agree()
    assert reading["metadata"]["event"] == "confirm"
    assert states(board) == ["previous", "confirmed"]

    console = board.power_on(RUNNING)
    assert "select: slot B, the confirmed image, image 1.1.0" in console
    assert "payload good: hand-off slot B confirmed attempt 0, image 1.1.0, event none" in console
    assert "confirmed slot" not in console
    assert states(board) == ["previous", "confirmed"]


# ------------------------------------------------------------- trials that never confirm


def _trial_rolls_back(board, kind: str, cause: str, watchdog: bool = False) -> str:
    board.factory(board.image("good", "a"))
    board.stage(board.image(kind, "b", "1.1.0"))
    console = board.power_on(r"payload good: hand-off slot A confirmed attempt 0, image 1\.0\.0, "
                             r"event rollback; reset cause \w+", watchdog_expected=watchdog)
    for attempt in (1, 2, 3):
        assert f"select: slot B as a trial, attempt {attempt} of 3, image 1.1.0" in console
    assert "select: slot B as a trial, attempt 4" not in console
    assert ("select: rolled back: the trial in slot B used its 3 attempts without confirming "
            "itself and is rejected") in console
    assert (f"payload good: hand-off slot A confirmed attempt 0, image 1.0.0, event rollback; "
            f"reset cause {cause}") in console
    assert_stack_peaks(console)
    reading = board.readings_agree()
    assert reading["metadata"]["event"] == "rollback"
    assert states(board) == ["confirmed", "rejected"]
    return console


def test_payload_fault_b_faults_three_times_and_is_rolled_back(board):
    console = _trial_rolls_back(board, "fault", "IMAGE_FAULT")
    assert starts(console, "IMAGE_FAULT") == 3
    assert len(re.findall(r"FATAL UsageFault", console)) == 3, console


def test_payload_hang_b_is_reset_by_the_bootloaders_watchdog_three_times(board):
    console = _trial_rolls_back(board, "hang", "WATCHDOG", watchdog=True)
    assert starts(console, "WATCHDOG") == 3
    assert "payload hang: interrupts masked, spinning, the watchdog not kicked" in console


def test_payload_nmihang_b_is_rolled_back_with_cause_power_on(board):
    """Its own NMI handler hangs, so the watchdog's second expiry resets the system with nothing
    written: the start after it reads POWER_ON (the documented limit, cm3_retained.h)."""
    console = _trial_rolls_back(board, "nmihang", "POWER_ON")
    assert starts(console, "WATCHDOG") == 0
    assert starts(console, "POWER_ON") == 4


def test_payload_reset_b_requests_three_resets_and_is_rolled_back(board):
    console = _trial_rolls_back(board, "reset", "REQUESTED")
    assert starts(console, "REQUESTED") == 3


# ------------------------------------------------------------------ images that never start


def _rejected_at_select(board, console: str) -> None:
    """The trial in B is rejected at select without an attempt, and A runs."""
    assert ("select: rolled back: the trial in slot B does not validate and is rejected"
            in console)
    assert "as a trial" not in console, "an attempt was used"
    assert "jump: slot B" not in console
    assert "payload good (linked for slot A): entry VTOR 0x21002100" in console
    assert ("payload good: hand-off slot A confirmed attempt 0, image 1.0.0, event reject; "
            "reset cause POWER_ON") in console
    assert_stack_peaks(console)
    assert board.readings_agree()["metadata"]["event"] == "reject"
    assert states(board) == ["confirmed", "rejected"]


def _a_linked_trial_in_b(board) -> None:
    """Slot B holds the A-linked good payload 1.1.0 as a trial whose record names that image
    (its id): lib/image and the id check accept the slot, so only the vector-table check can
    refuse it. The flash tool refuses to stage it, so a staged B-image is replaced raw by it and
    the record is made to name it."""
    board.factory(board.image("good", "a"))
    refused = board.tool("stage", "--no-wait", "--target", "mps2-an385",
                         board.image_file(board.image("good", "a", "1.1.0")))
    assert refused.returncode == 2 and "bad_vector_table:reset" in refused.stdout + refused.stderr
    board.stage(board.image("good", "b", "1.1.0"))
    board.replace_slot(SLOT_B, board.image("good", "a", "1.1.0"))
    board.name_slot_image_in_record(SLOT_B)
    slot_b = board.readings_agree()["slots"][SLOT_B]
    assert (slot_b["state"], slot_b["validation"], slot_b["id_matches_record"]) == (
        "trial", "ok", True)


def test_an_image_linked_for_a_staged_in_b_is_rejected_at_select(board):
    _a_linked_trial_in_b(board)
    console = board.power_on(RUNNING)
    _rejected_at_select(board, console)
    assert "select: the image in slot B: bad_vector_table:reset" in console


def test_a_flipped_payload_bit_is_rejected_at_select(board):
    board.factory(board.image("good", "a"))
    board.stage(board.image("good", "b", "1.1.0"))
    board.flip_bit(flash_format.SLOTS[SLOT_B][0] + PAYLOAD + 1000, bit=3)
    console = board.power_on(RUNNING)
    _rejected_at_select(board, console)
    assert "select: the image in slot B: bad_digest" in console


def _nothing_bootable(board, slot_a: str, slot_b: str = "bad_magic") -> None:
    console = board.power_on(r"nothing bootable: .*\n.*stack peak \d+ of 8192 bytes")
    assert (f"nothing bootable: slot A {slot_a}, slot B {slot_b}, and the metadata allow "
            f"neither") in console
    assert "jump:" not in console and "payload" not in console.replace("payload_size", "")
    assert starts(console, r"\w+") == 1
    assert_stack_peaks(console)


def test_an_erased_flash_is_nothing_bootable(board):
    board.factory_state({})
    _nothing_bootable(board, "bad_magic")
    board.readings_agree()


def test_an_image_linked_for_b_in_slot_a_is_not_adopted(board):
    board.factory_state({SLOT_A: board.image("good", "b")})
    _nothing_bootable(board, "bad_vector_table:reset")
    assert board.readings_agree()["metadata"]["have_record"] is False


@pytest.mark.parametrize("word, change, verdict", [
    pytest.param(1, lambda w: w & ~1, "reset", id="thumb_bit_of_the_reset_handler_cleared"),
    pytest.param(0, lambda w: CELL + 8, "stack", id="stack_in_the_retained_cell"),
])
def test_a_repacked_image_with_a_bad_table_is_refused(board, word, change, verdict):
    bad = repacked(board, "good", "a", word, change)
    # By the flash tool, for the M3...
    refused = board.tool("factory", "--no-wait", "--target", "mps2-an385", board.image_file(bad))
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert f"bad_vector_table:{verdict}" in refused.stdout + refused.stderr
    # ...and by the bootloader, placed raw: not adopted.
    board.factory_state({SLOT_A: bad})
    _nothing_bootable(board, f"bad_vector_table:{verdict}")
    board.readings_agree()


def test_an_image_for_the_host_target_is_not_started(board):
    board.factory_state({SLOT_A: board.pack(board.payload("good", "a"), target="host")})
    _nothing_bootable(board, "bad_target")
    assert [slot["validation"] for slot in board.readings_agree()["slots"]] == [
        "bad_target", "bad_magic"]


# ------------------------------------------------- the answer to a failed check before the jump
# The fault-injection bootloaders: no_select_table lets every table pass select, so that only
# the jump check's vector-table check (d) stops an image linked for the other slot; slot_write
# programs the selected slot through lib/boot's device after select, which the write guard must
# refuse and the check of the guard's count (e) must answer. A trial then resets with
# IMAGE_FAULT (its attempt used), a confirmed image halts the bootloader.


def test_a_confirmed_image_that_fails_the_jump_check_halts_the_bootloader(board):
    board.factory_state({SLOT_A: board.image("good", "b")})
    console = board.power_on(HALTED_OR_JUMPED, boot="boot_fault_no_select_table")
    assert "fault-injection build: no vector-table step at select" in console
    assert "select: adopted the image in slot A as the confirmed one (factory state)" in console
    assert "boot: jump refused: slot A fails the check before the jump: reset" in console
    assert HALTED in console, "the bootloader jumped"
    assert "boot: jump: slot" not in console and "payload good" not in console
    assert starts(console, r"\w+") == 1
    assert_stack_peaks(console)
    assert states(board) == ["confirmed", "empty"]


def test_a_trial_that_fails_the_jump_check_uses_its_attempts_and_is_rolled_back(board):
    _a_linked_trial_in_b(board)
    console = board.power_on(r"payload good: hand-off slot A confirmed attempt 0, image 1\.0\.0, "
                             r"event rollback; reset cause \w+", boot="boot_fault_no_select_table")
    assert "fault-injection build: no vector-table step at select" in console
    for attempt in (1, 2, 3):
        assert f"select: slot B as a trial, attempt {attempt} of 3, image 1.1.0" in console
    assert "select: slot B as a trial, attempt 4" not in console
    assert len(re.findall(r"boot: jump refused: slot B fails the check before the jump: reset",
                          console)) == 3
    assert starts(console, "IMAGE_FAULT") == 3
    assert "boot: jump: slot B" not in console and "linked for slot B" not in console
    assert ("select: rolled back: the trial in slot B used its 3 attempts without confirming "
            "itself and is rejected") in console
    assert ("payload good: hand-off slot A confirmed attempt 0, image 1.0.0, event rollback; "
            "reset cause IMAGE_FAULT") in console
    assert_stack_peaks(console)
    assert board.readings_agree()["metadata"]["event"] == "rollback"
    assert states(board) == ["confirmed", "rejected"]


def test_a_write_outside_the_metadata_stops_every_jump(board):
    board.factory(board.image("good", "a"))
    board.stage(board.image("good", "b", "1.1.0"))
    console = board.power_on(HALTED_OR_JUMPED, boot="boot_fault_slot_write")
    assert "fault-injection build: a slot written after select" in console
    # The trial in B: refused three times, each start after it an IMAGE_FAULT, then rolled back.
    assert len(re.findall(r"fault injection: a program at 0x201ff8 through lib/boot's device: "
                          r"refused", console)) == 3
    assert len(re.findall(r"boot: jump refused: slot B fails the check before the jump: written",
                          console)) == 3
    assert starts(console, "IMAGE_FAULT") == 3
    assert ("select: rolled back: the trial in slot B used its 3 attempts without confirming "
            "itself and is rejected") in console
    # Then the confirmed A: refused as well, and the bootloader halts.
    assert "fault injection: a program at 0x101ff8 through lib/boot's device: refused" in console
    assert "boot: jump refused: slot A fails the check before the jump: written" in console
    assert HALTED in console, "the bootloader jumped"
    assert "boot: jump: slot" not in console and "payload good" not in console
    assert_stack_peaks(console)
    # The guard changed nothing: the last unit of each slot is still erased.
    flash = board.flash.read_bytes()
    for offset, size in flash_format.SLOTS:
        assert flash[offset + size - 8:offset + size] == b"\xff" * 8
    assert board.readings_agree()["metadata"]["event"] == "rollback"
    assert states(board) == ["confirmed", "rejected"]
