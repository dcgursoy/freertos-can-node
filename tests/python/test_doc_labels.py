# SPDX-License-Identifier: MIT
"""No tracked text refers to a planning document that is not in the repository.

A phase is defined by the README's table, a commit by git. A milestone of the project's plan, a
"design stage" or a section of a design document is defined nowhere a reader of the repository can
look, so a text that dates or justifies something by one says nothing. Refused are:

  - a milestone's label, an M and its number, but for a processor: "Cortex-M3", "a Cortex-M3
    or M4", "the M3";
  - the design stage, notes, document or section, and something that is "the design's";
  - a markdown file that no tracked file is named like.

Every tracked text file is read whole, code and comments alike, since no code here needs such a
word; a phrase is found across a line break and the comment sign after it. Left out are this
file, whose planted texts are what it refuses; the recorded results (results/), which are never
edited; and the submodules, whose files git does not list.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SUFFIXES = {".c", ".cmake", ".dbc", ".h", ".ld", ".md", ".patch", ".py", ".sh", ".toml", ".txt",
            ".yml"}
LEFT_OUT = {"tests/python/test_doc_labels.py"}
# The planted documents of test_doc_pointers.py, written into its scratch checkouts.
PLANTED = {"x.md"}

# White space, or a line break and the sign that goes on with a comment.
_GAP = r"(?:[ \t]+|[ \t]*\n[ \t]*(?:(?:\*|//|#:?)[ \t]*)?)"
_MILESTONE = re.compile(
    rf"(?:\b(?P<article>[Tt]he|[Aa]n){_GAP})?"
    r"(?<!\w)(?<!Cortex-)(?<!Cortex-M\d or )(?P<label>M[1-9]\d?)\b")
_DESIGN = re.compile(
    rf"\b[Dd]esign(?:-|{_GAP})(?:stage|notes?|document|section)\b|\b[Tt]he{_GAP}design's\b")
_MARKDOWN = re.compile(r"[\w-]+\.md\b")


def tracked_texts(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files"], check=True, capture_output=True,
                         text=True).stdout
    return [path for path in out.splitlines()
            if Path(path).suffix in SUFFIXES and not path.startswith("results/")
            and path not in LEFT_OUT]


def labels(text: str, markdown: set[str]) -> list[tuple[int, str]]:
    """The references refused in a text, each with its line; markdown holds the names of the
    markdown files there are."""
    found = []
    for match in _MILESTONE.finditer(text):
        if not (match["article"] and match["label"] == "M3"):
            found.append((match.start("label"), match["label"]))
    found += [(match.start(), " ".join(match[0].split())) for match in _DESIGN.finditer(text)]
    found += [(match.start(), match[0]) for match in _MARKDOWN.finditer(text)
              if match[0] not in markdown]
    return [(text.count("\n", 0, start) + 1, what) for start, what in sorted(found)]


def test_no_text_refers_to_a_plan_that_is_not_in_the_repository():
    texts = tracked_texts(ROOT)
    markdown = {Path(path).name for path in texts if path.endswith(".md")} | PLANTED
    wrong = [f"{path}:{line}: {what}" for path in texts
             for line, what in labels((ROOT / path).read_text(encoding="utf-8"), markdown)]
    assert not wrong, "\n".join(wrong)


def test_the_documents_the_sources_and_the_tests_are_read():
    texts = tracked_texts(ROOT)
    assert {"README.md", "bench/README.md", "bench/target.py", "docs/target.md", "docs/bug-log.md",
            "app/task_table.c", "lib/boot/boot.h", "platform/cm3/cm3_can.h",
            "platform/cm3/ld/memory.ld", "tools/fcn_tools/canbridge.py", "scripts/build.sh",
            "tests/python/test_doc_pointers.py", "tests/cm3/CMakeLists.txt"} <= set(texts)
    assert not [path for path in texts if path.startswith(("results/", "third_party/"))]


def test_a_milestone_is_found_and_the_processor_is_not():
    text = "Before M8, as (M5) did.\nM8's tests, milestone M12, in M3, the M4, M3 or M6.\n"
    assert labels(text, set()) == [
        (1, "M8"), (1, "M5"), (2, "M8"), (2, "M12"), (2, "M3"), (2, "M4"), (2, "M3"), (2, "M6")]
    assert labels("A Cortex-M3 or M4, a Cortex-M33: the M3, an M3, and the\n * M3 of `pre_m8`, "
                  "CM3_M1, mps2-an385 -M x.\n", set()) == []


def test_a_reference_to_a_design_document_is_found():
    text = "at the design stage, a design-stage probe\n * (design\n * section 4)\n"
    assert labels(text, set()) == [
        (1, "design stage"), (1, "design-stage"), (2, "design * section")]
    assert labels("The design notes said so, for the\n#: design's 1 s.\n", set()) == [
        (1, "design notes"), (1, "the #: design's")]
    assert labels("The design budgets; the design below keeps a state.\n", set()) == []


def test_a_markdown_file_that_is_not_there_is_found():
    assert labels("See docs/update.md#x and\n(scratch e2e-reproduction.md).\n", {"update.md"}) == [
        (2, "e2e-reproduction.md")]
