# SPDX-License-Identifier: MIT
"""The schedulability report that docs/architecture.md quotes for the node's task table is the
report fcn_tools.sched gives for the table the release node writes.

The section "The result for the node's task table" quotes an excerpt of the report and argues
from its figures: the response times, `can_tx`'s margin and its blocking. Its prose once kept
`can_tx`'s blocking of phase 4 (B = 25) after phase 5 had made it 30, because nothing compared
the two. Here the node runs for a second, as the section's commands run it, and its table is
analysed as the section analyses it; every line of the excerpt must be a line of the report, in
the same order, and every blocking (B = n) and the margin (`can_tx`'s, s of D µs) the prose
states must be the report's figures for `can_tx`. A change of a budget, a priority or a critical
section in app/task_table.c then fails here until the section says what the report says.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fcn_tools import sched
from fcn_tools.node import EXIT_OK

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "architecture.md"
SECTION = "### The result for the node's task table"

# The fenced block that quotes the report is the one that begins as the report's body does.
_EXCERPT_START = "Utilisation U = "
_BLOCKING = re.compile(r"\bB = (\d+)\b")
_MARGIN = re.compile(r"`can_tx`'s, (\d+) of (\d+) µs")


def _section() -> tuple[list[str], str]:
    """The excerpt's lines and the prose (everything outside fenced blocks) of the section."""
    lines = DOC.read_text(encoding="utf-8").splitlines()
    assert SECTION in lines, f"{DOC.name} has no section {SECTION!r}"
    blocks: list[list[str]] = []
    prose: list[str] = []
    fenced = False
    for line in lines[lines.index(SECTION) + 1:]:
        if line.startswith("```"):
            fenced = not fenced
            if fenced:
                blocks.append([])
        elif fenced:
            blocks[-1].append(line)
        elif line.startswith("#"):
            break  # the next heading ends the section
        else:
            prose.append(line)
    excerpts = [block for block in blocks if block and block[0].startswith(_EXCERPT_START)]
    assert len(excerpts) == 1, "the section quotes the report in exactly one fenced block"
    return excerpts[0], "\n".join(prose)


@pytest.fixture
def report(start_node) -> tuple[sched.Analysis, list[str]]:
    node = start_node("--duration-s", "1")
    assert node.wait(timeout=20) == EXIT_OK
    analysis = sched.analyse(sched.parse_table(json.dumps(node.stats()["task_table"])))
    return analysis, sched.format_report(analysis, "task_table.json").splitlines()


def test_the_excerpt_in_the_architecture_is_the_report_for_the_nodes_task_table(report):
    _, lines = report
    excerpt, _ = _section()
    position = 0
    for line in excerpt:
        if not line.strip():
            continue  # the excerpt leaves out lines, and with them some of the blank ones
        assert line in lines[position:], (
            f"{DOC.name} quotes a line that the report does not have at this point:\n{line}\n\n"
            "The report:\n" + "\n".join(lines))
        position = lines.index(line, position) + 1


def test_the_blocking_and_the_margin_of_can_tx_in_the_prose_are_the_reports(report):
    analysis, _ = report
    _, prose = _section()
    can_tx = next(result for result in analysis.results if result.task.name == "can_tx")
    # The prose states only can_tx's blocking, as B = n, and its margin of all the tasks'.
    stated = [int(value) for value in _BLOCKING.findall(prose)]
    assert stated, f"{DOC.name} no longer states can_tx's blocking as B = n"
    assert set(stated) == {can_tx.blocking.blocking_us}, can_tx.blocking
    margins = [(int(slack), int(deadline)) for slack, deadline in _MARGIN.findall(prose)]
    assert margins == [(can_tx.slack_us, can_tx.task.deadline_us)]
