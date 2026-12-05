# SPDX-License-Identifier: MIT
"""The expected files of the node's statistics writer (tests/platform/node_stats_json/, compared
byte for byte by tests/platform/test_node_stats_json.c). The C test cannot read JSON: this one
checks that each file is JSON with no member twice, that the file with every optional part
there and the one with every value its own have the same members, and that the one with
every part missing has these and nothing else missing. A writer that matches the files then
writes JSON, and an update of one file that the others did not get shows here.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

EXPECTED = Path(__file__).resolve().parents[1] / "platform" / "node_stats_json"

#: What "zero" leaves out, as test_node_stats_json.c makes it: the trace (false instead of an
#: object), the watchdog manager's entities (none), the task table's sporadic task and the
#: critical section (only one task, periodic, without a mutex), the flash task's description,
#: and the names of the messages, which are keys (one message without a name: "unknown").
_MISSING_IN_ZERO = ("trace.", "watchdog_manager.entities[].",
                    "task_table.tasks[].critical_sections[].",
                    "task_table.tasks[].min_interarrival_us",
                    "confirm.flash_task.have_record", "confirm.flash_task.seq",
                    "confirm.flash_task.active_slot", "confirm.flash_task.trial_slot",
                    "confirm.flash_task.attempts_used", "confirm.flash_task.records_valid")


def _no_member_twice(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    twice = sorted({key for key in keys if keys.count(key) > 1})
    assert not twice, f"members given twice: {twice}"
    return dict(pairs)


def _load(name: str) -> object:
    return json.loads((EXPECTED / f"{name}.json").read_text(encoding="ascii"),
                      object_pairs_hook=_no_member_twice)


def _members(value: object, prefix: str = "") -> set[str]:
    """The path of every member, arrays as [], the names of the messages as *."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            name = "*" if prefix == "telemetry.messages." else key
            found.add(f"{prefix}{name}")
            found |= _members(item, f"{prefix}{name}.")
    elif isinstance(value, list):
        for item in value:
            found |= _members(item, f"{prefix[:-1]}[].")
    return found


@pytest.mark.parametrize("name", ["zero", "max", "distinct"])
def test_an_expected_file_is_json_with_no_member_twice(name):
    stats = _load(name)
    assert stats["schema"] == "fcn.node_stats/1"


def test_the_full_files_have_the_same_members():
    assert _members(_load("max")) == _members(_load("distinct"))


def test_the_file_of_zeros_lacks_only_the_missing_parts():
    full = _members(_load("max"))
    zero = _members(_load("zero"))
    assert zero <= full | {"trace"}
    missing = full - zero
    assert all(member.startswith(_MISSING_IN_ZERO) for member in missing), sorted(
        member for member in missing if not member.startswith(_MISSING_IN_ZERO))
    # The trace is there in every file: false in "zero", an object in the others.
    assert _load("zero")["trace"] is False
