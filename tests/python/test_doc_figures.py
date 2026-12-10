# SPDX-License-Identifier: MIT
"""Figures the documents quote from a result or from the tests are the ones there.

docs/update.md says how much of a slot the release node's image leaves free. Its newest row was
two phases old while results/updates.json already held the size of a larger image; here the row
of the measured build has to give the result's commit, its payload and the room it leaves.

docs/diagnostics.md states the protocol timers every system test on the diagnostic connection
accepts as bounds, and the pauses that keep the tests clear of them. Here each figure has to be
the constant the tests use, and the README's test rules have to point at that section.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from fcn_tools import image, tester

ROOT = Path(__file__).resolve().parents[2]

TIMERS_SECTION = "### The protocol's own timers in the system tests"
TIMERS_ANCHOR = "docs/diagnostics.md#the-protocols-own-timers-in-the-system-tests"


def _section(doc: str, heading: str) -> str:
    """The text of the section, its lines joined, up to the next heading."""
    lines = (ROOT / doc).read_text(encoding="utf-8").splitlines()
    assert heading in lines, f"{doc} has no section {heading!r}"
    body = lines[lines.index(heading) + 1:]
    end = next((n for n, line in enumerate(body) if line.startswith("#")), len(body))
    return " ".join(" ".join(body[:end]).split())


def _constant(path: str, name: str) -> float:
    """The value of a module's constant, read without importing it (the system tests' modules
    need their own conftest)."""
    for node in ast.parse((ROOT / path).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == [name]:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path} has no constant {name}")


def test_the_slot_table_has_the_image_the_update_result_measured():
    result = json.loads((ROOT / "results" / "updates.json").read_text(encoding="utf-8"))
    size = result["summary"]["updates_socketcan"]["image_bytes"]["value"]
    commit = result["provenance"]["git_commit"][:7]
    payload = size - image.HEADER_SIZE
    spare = image.HOST_SLOT_SIZE - size
    text = (ROOT / "docs" / "update.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines()
            if line.startswith("| release, final runs") and f"({commit})" in line]
    assert len(rows) == 1, f"docs/update.md has {len(rows)} rows for the build {commit}"
    cells = [cell.strip() for cell in rows[0].strip("|").split("|")]
    assert cells[2:] == [f"{payload:,}", f"yes, with {spare:,} bytes to spare"]
    assert f"`image_bytes` {size:,} with the header" in text


def test_the_protocol_timers_the_tests_accept_are_the_ones_they_use():
    section = _section("docs/diagnostics.md", TIMERS_SECTION)
    iso_tp = f"{tester.NODE_TIMEOUT_S * 1000:.0f} ms"
    assert f"N_Bs and N_Cr, {iso_tp}" in section
    assert f"N_As and N_Ar, {iso_tp}" in section
    assert f"S3server, {tester.S3_SERVER_S * 1000:.0f} ms" in section
    quiet = _constant("tests/system/test_diag_isotp.py", "QUIET_IN_TIMER_S")
    assert f"`QUIET_IN_TIMER_S`, {quiet:g} s" in section
    assert f"leaves the host {tester.NODE_TIMEOUT_S - quiet:g} s of the timer" in section
    assert f"`BEYOND_TIMEOUT_S`, {tester.BEYOND_TIMEOUT_S:g} s" in section
    assert f"`BEYOND_S3_S`, {tester.BEYOND_S3_S:g} s" in section


def test_the_readme_s_test_rules_point_at_the_protocol_timers():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    rules = [part for part in re.split(r"\n\s*\n", readme) if "`TimingToleranceMissed`" in part]
    assert len(rules) == 1
    assert f"]({TIMERS_ANCHOR})" in rules[0]
