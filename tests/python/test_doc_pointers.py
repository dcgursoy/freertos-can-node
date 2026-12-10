# SPDX-License-Identifier: MIT
"""The line pointers of the documents name lines that exist, and the tests they name exist.

A pointer is a path with a line or a range of lines: `memory.ld:46`, `lib/log/log.c:7-9`,
`[image.ld](../platform/cm3/ld/image.ld):70`, `file.c#L12-L14`, and `:71` after one of those
in the same paragraph, which names another line of the same file. Each must name a file of the
checkout and lines that file has; a bare file name must name one file, either a file the document
links to or the only tracked file of that name. A code span must stand right next to the pointer
(`` `name` (file.c:12) ``, `` `name`, file.c:12 `` or ``file.c:12 (`name`)``), and the lines
named, or the three on either side of them, must hold that name as a whole word.

The name is required because without it only the file and the range could be checked, and lines
that moved inside the file would go unnoticed. Better still, the documents name a test, a function
or a section instead of a line, as the bug log's rule 2 says of tests. The name check proves only
as much as the name is rare: a name used all over its file still passes after a small drift.

A test named instead of its line must exist: a code span that holds a test's name (`` `test_x` ``,
`` `test_x()` ``, `` `test_x[id]` `` or `` `tests/python/test_y.py::test_x` ``) must name a test
function of the tracked files of tests/, or one of those files by its stem, as a test program is
named.

The documents checked are README.md, docs/*.md, bench/README.md and the tracked files of scripts/
(their comments only), without the bug log, whose records quote the lines and the tests of the
sources the run used (its own rule 2). Fenced code blocks are left out too: they quote output and
commands, not pointers kept current.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

LEFT_OUT = {"docs/bug-log.md"}

# How far from the lines named a code span next to a pointer may be found.
NEIGHBOURS = 3

_EXTENSIONS = r"(?:c|h|py|ld|sh|S|s|md|yml|yaml|txt|cmake|json|toml|cfg|ini|patch)"
_LINES = r"(?P<first>\d+)(?:-L?(?P<last>\d+))?"
# A markdown link with the line after it: [text](target):12.
_LINKED = re.compile(r"\]\((?P<link>[^)\s#]+)(?:#[^)\s]*)?\):" + _LINES + r"\b")
# A written path with the line: dir/file.c:12, file.c#L12-L14. The look-behind keeps a URL's
# port and the middle of a longer word out.
_WRITTEN = re.compile(
    r"(?<![\w./:-])(?P<path>[\w./-]*\w\." + _EXTENSIONS + r")(?::|#L)" + _LINES + r"\b")
# Another line of the file the paragraph's last pointer named: ", :71", "at :71", or ":71" at
# the start of a line.
_FURTHER = re.compile(r"(?:(?<=[\s(;])|^):" + _LINES + r"\b")
_SPAN_BEFORE = re.compile(r"`(?P<name>[A-Za-z_]\w*)`,? \(?$")
_SPAN_AFTER = re.compile(r"^\)?,? \(`(?P<name>[A-Za-z_]\w*)`")
# A code span that names a test, and the definition of one in C or Python.
_TEST_SPAN = re.compile(r"`(?:[\w./-]+::)?(?P<name>test_\w+)(?:\(\))?(?:\[[^`\]]*\])?`")
_TEST_DEFINITION = re.compile(r"^[ \t]*(?:def|(?:static )?void) (test_\w+)\(", re.MULTILINE)


@dataclass
class Pointer:
    doc: str            # repository path of the document
    line: int           # its line in the document
    text: str           # the pointer as written
    target: Path | None
    first: int
    last: int
    name: str | None    # the code span next to it, if any

    def where(self) -> str:
        return f"{self.doc}:{self.line}: {self.text}"


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files"], check=True, capture_output=True,
                         text=True).stdout
    return out.splitlines()


def _text_lines(doc: Path) -> list[tuple[int, str]]:
    """The lines of a document that may hold pointers, numbered from 1: a markdown file without
    its fenced code blocks, a script's comments."""
    lines = doc.read_text().splitlines()
    kept = []
    if doc.suffix == ".md":
        fenced = False
        for number, line in enumerate(lines, 1):
            if line.lstrip().startswith(("```", "~~~")):
                fenced = not fenced
            elif not fenced:
                kept.append((number, line))
        return kept
    for number, line in enumerate(lines, 1):
        stripped = line.lstrip()
        comment = None
        if stripped.startswith(("#", "//", "/*", "*")):
            comment = stripped
        elif " # " in line:
            comment = line.split(" # ", 1)[1]
        if comment is not None:
            kept.append((number, comment))
    return kept


def _links(text: str, doc_dir: Path) -> list[Path]:
    return [(doc_dir / link).resolve()
            for link in re.findall(r"\]\(([^)\s#]+)(?:#[^)\s]*)?\)", text)
            if "://" not in link]


def _resolve(written: str, doc: Path, linked: list[Path], tracked: list[str],
             root: Path) -> Path | None:
    if "/" in written:
        for base in (root, doc.parent):
            candidate = (base / written).resolve()
            if candidate.is_file():
                return candidate
        return None
    same_name = {path for path in linked if path.name == written and path.is_file()}
    if len(same_name) == 1:
        return same_name.pop()
    if same_name:
        return None
    tracked_same = [path for path in tracked if Path(path).name == written]
    if len(tracked_same) == 1:
        return root / tracked_same[0]
    return None


def scan(doc: Path, root: Path = ROOT, tracked: list[str] | None = None) -> list[Pointer]:
    """Every pointer of a document, its file resolved (None where it names none or several)."""
    if tracked is None:
        tracked = tracked_files(root)
    numbered = _text_lines(doc)
    linked = _links("\n".join(line for _, line in numbered), doc.parent)
    relative = doc.relative_to(root).as_posix()
    pointers = []
    last_target: Path | None = None
    for number, line in numbered:
        if not line.strip():
            last_target = None              # a paragraph ends
            continue
        # (start, match, file): a linked pointer starts at its link's "[".
        found: list[tuple[int, re.Match, Path | None]] = []
        for match in _LINKED.finditer(line):
            if "://" in match["link"]:
                continue                    # a line of another site's file: not checkable here
            target = (doc.parent / match["link"]).resolve()
            bracket = line.rfind("[", 0, match.start())
            found.append((bracket if bracket >= 0 else match.start(), match,
                          target if target.is_file() else None))
        for pattern in (_WRITTEN, _FURTHER):
            for match in pattern.finditer(line):
                if not any(m.start() <= match.start() < m.end() for _, m, _ in found):
                    found.append((match.start(), match,
                                  _resolve(match["path"], doc, linked, tracked, root)
                                  if pattern is _WRITTEN else None))
        found.sort(key=lambda item: item[0])
        for start, match, target in found:
            if match.re is _FURTHER:
                target = last_target
            else:
                last_target = target
            first = int(match["first"])
            last = int(match["last"]) if match["last"] else first
            before = _SPAN_BEFORE.search(line[:start])
            after = _SPAN_AFTER.match(line[match.end():])
            name = after["name"] if after else before["name"] if before else None
            pointers.append(Pointer(relative, number, line[start:match.end()], target, first,
                                    last, name))
    return pointers


def problem(pointer: Pointer, need_name: bool = True) -> str | None:
    """What is wrong with a pointer, or None. need_name=False skips the rule that a pointer
    needs a name, so that the planted tests can check the range on its own."""
    if pointer.target is None:
        return "names no file of the checkout, or more than one: write its path"
    lines = pointer.target.read_text(errors="replace").splitlines()
    if not 1 <= pointer.first <= pointer.last <= len(lines):
        return f"{pointer.target.name} has {len(lines)} lines"
    if pointer.name is None:
        if need_name:
            return "has no `name` next to it: name the function, test or section instead"
        return None
    # A whole word, so that `a` is not found inside every line that holds an "a".
    word = re.compile(rf"\b{re.escape(pointer.name)}\b")
    window = lines[max(pointer.first - 1 - NEIGHBOURS, 0):pointer.last + NEIGHBOURS]
    if not any(word.search(line) for line in window):
        return f"`{pointer.name}` is not at or next to those lines"
    return None


def known_tests(root: Path, tracked: list[str]) -> set[str]:
    """The test functions of the tracked files of tests/, and the stems of those files."""
    known = set()
    for path in tracked:
        if path.startswith("tests/") and path.endswith((".c", ".py")):
            known.add(Path(path).stem)
            known.update(_TEST_DEFINITION.findall((root / path).read_text(encoding="utf-8")))
    return known


def unknown_tests(doc: Path, root: Path, known: set[str]) -> list[str]:
    """The tests a document names that do not exist."""
    relative = doc.relative_to(root).as_posix()
    return [f"{relative}:{number}: {match[0]} names no test of tests/"
            for number, line in _text_lines(doc) for match in _TEST_SPAN.finditer(line)
            if match["name"] not in known]


def documents(root: Path, tracked: list[str]) -> list[Path]:
    """The documents to check. Scripts come from the tracked list, so that an editor's swap file
    or byte code under scripts/, which .gitignore expects, is not read as a script."""
    docs = [root / "README.md", root / "bench" / "README.md"]
    docs += sorted((root / "docs").glob("*.md"))
    docs += [root / path for path in sorted(tracked) if path.startswith("scripts/")]
    return [doc for doc in docs if doc.relative_to(root).as_posix() not in LEFT_OUT]


@pytest.fixture(scope="module")
def tracked() -> list[str]:
    return tracked_files(ROOT)


@pytest.fixture(scope="module")
def known(tracked) -> set[str]:
    return known_tests(ROOT, tracked)


every_document = pytest.mark.parametrize("doc", documents(ROOT, tracked_files(ROOT)),
                                         ids=lambda doc: doc.relative_to(ROOT).as_posix())


@every_document
def test_every_line_pointer_names_an_existing_line(doc, tracked):
    wrong = [f"{pointer.where()}: {why}" for pointer in scan(doc, ROOT, tracked)
             if (why := problem(pointer)) is not None]
    assert not wrong, "\n".join(wrong)


@every_document
def test_every_test_a_document_names_exists(doc, known):
    wrong = unknown_tests(doc, ROOT, known)
    assert not wrong, "\n".join(wrong)


def test_the_documents_checked_are_the_ones_the_docstring_names(tracked):
    checked = {doc.relative_to(ROOT).as_posix() for doc in documents(ROOT, tracked)}
    assert {"README.md", "bench/README.md", "docs/update.md", "docs/faults.md", "docs/target.md",
            "scripts/build.sh", "scripts/wsl/build-vcan-module.sh"} <= checked
    assert not checked & LEFT_OUT
    assert {path for path in checked if path.startswith("scripts/")} == {
        path for path in tracked if path.startswith("scripts/")}


def test_an_untracked_file_under_scripts_is_not_read(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "x.sh").write_text("# lib/a.c:1\n")
    (tmp_path / "scripts" / ".x.sh.swp").write_bytes(b"\xcb\x00\xff")
    scripts = [doc for doc in documents(tmp_path, ["scripts/x.sh"]) if "scripts" in doc.parts]
    assert scripts == [tmp_path / "scripts" / "x.sh"]


# The scratch checkout: lib/a.c has 13 lines, `first` on line 10; src/a.c has 20 lines,
# `second` on line 15.
_SOURCES = {
    "lib/a.c": "int a;\n" + "\n" * 8 + "int first(void)\n{\n    return a;\n}\n",
    "src/a.c": "\n" * 14 + "int second(void)\n{\n    return 2;\n}\n\n\n",
}


def _planted(tmp_path: Path, text: str, name: str = "docs/x.md",
             tracked: tuple[str, ...] = ("lib/a.c",), need_name: bool = False) -> list[str]:
    """The problems of a document holding text, in a scratch checkout that tracks the sources
    named by tracked (both exist on disk)."""
    for path, source in _SOURCES.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(source)
    doc = tmp_path / name
    doc.parent.mkdir(exist_ok=True)
    doc.write_text(text)
    return [f"{pointer.text}: {why}"
            for pointer in scan(doc, tmp_path, list(tracked))
            if (why := problem(pointer, need_name)) is not None]


def test_a_pointer_past_the_end_of_its_file_is_found(tmp_path):
    assert _planted(tmp_path, "See [a.c](../lib/a.c):10-12, :19, and a.c:4.\n") == [
        ":19: a.c has 13 lines"]
    assert _planted(tmp_path, "In lib/a.c:14 and a.c#L2-L18.\n") == [
        "lib/a.c:14: a.c has 13 lines", "a.c#L2-L18: a.c has 13 lines"]


def test_a_name_next_to_a_pointer_has_to_be_near_its_lines(tmp_path):
    assert _planted(tmp_path, "`first` (a.c:10) and a.c:1 (`a`).\n") == []
    assert _planted(tmp_path, "`first` (a.c:1) is far, `return` (a.c:13) is near.\n") == [
        "a.c:1: `first` is not at or next to those lines"]
    assert _planted(tmp_path, "`first` ([a.c](../lib/a.c):1), `first`, lib/a.c:9.\n") == [
        "[a.c](../lib/a.c):1: `first` is not at or next to those lines"]
    # A name written after the pointer is checked too.
    assert _planted(tmp_path, "In lib/a.c:1 (`first`).\n") == [
        "lib/a.c:1: `first` is not at or next to those lines"]
    # The name is a whole word: `fir` is not found inside "first".
    assert _planted(tmp_path, "`fir` (lib/a.c:10).\n") == [
        "lib/a.c:10: `fir` is not at or next to those lines"]


def test_a_pointer_without_a_name_fails_where_a_name_is_needed(tmp_path):
    assert _planted(tmp_path, "In lib/a.c:10, `first` (lib/a.c:10).\n", need_name=True) == [
        "lib/a.c:10: has no `name` next to it: name the function, test or section instead"]


def test_a_script_comment_is_checked_and_its_code_is_not(tmp_path):
    text = "#!/bin/sh\n# lib/a.c:20 is gone\ngrep x lib/a.c:30\necho a.c:30 # a.c:40 is gone\n"
    assert _planted(tmp_path, text, "scripts/x.sh") == [
        "lib/a.c:20: a.c has 13 lines", "a.c:40: a.c has 13 lines"]


def test_a_file_that_is_not_there_or_not_one_is_found(tmp_path):
    assert _planted(tmp_path, "In b.c:1 and lib/b.c:1.\n") == [
        "b.c:1: names no file of the checkout, or more than one: write its path",
        "lib/b.c:1: names no file of the checkout, or more than one: write its path"]
    # A further line in a new paragraph has no file to belong to.
    assert _planted(tmp_path, "In a.c:1.\n\nand :2.\n") == [
        ":2: names no file of the checkout, or more than one: write its path"]
    # A bare name that two tracked files share names neither.
    assert _planted(tmp_path, "In a.c:1.\n", tracked=("lib/a.c", "src/a.c")) == [
        "a.c:1: names no file of the checkout, or more than one: write its path"]
    # The document's own link settles it: line 15 is past the end of lib/a.c, not of src/a.c.
    assert _planted(tmp_path, "See [a.c](../src/a.c) and a.c:15.\n",
                    tracked=("lib/a.c", "src/a.c")) == []
    # Unless the document links to both.
    assert _planted(tmp_path, "See [a.c](../lib/a.c), [a.c](../src/a.c) and a.c:1.\n") == [
        "a.c:1: names no file of the checkout, or more than one: write its path"]


def test_a_named_test_that_does_not_exist_is_found(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_c.c").write_text("static void test_in_c(void)\n{\n}\n")
    (tmp_path / "tests" / "test_py.py").write_text(
        "def test_in_python(x):\n    test_called(x)\n\n\nclass T:\n    def test_method(self):\n")
    (tmp_path / "tests" / "test_untracked.c").write_text("void test_not_tracked(void)\n{\n}\n")
    known = known_tests(tmp_path, ["tests/test_c.c", "tests/test_py.py"])
    assert known == {"test_c", "test_py", "test_in_c", "test_in_python", "test_method"}
    doc = tmp_path / "x.md"
    doc.write_text("`test_in_c`, `test_in_python[a-1]`, `test_method()`, `test_c`, `test_c.c`,\n"
                   "`tests/test_py.py::test_in_python`. test_plain is no code span.\n"
                   "```\n`test_fenced`\n```\n")
    assert unknown_tests(doc, tmp_path, known) == []
    doc.write_text("`test_in`, `test_called()`,\n`test_gone[a]`, `tests/test_py.py::test_gone`\n")
    assert unknown_tests(doc, tmp_path, known) == [
        "x.md:1: `test_in` names no test of tests/",
        "x.md:1: `test_called()` names no test of tests/",
        "x.md:2: `test_gone[a]` names no test of tests/",
        "x.md:2: `tests/test_py.py::test_gone` names no test of tests/"]


def test_fenced_blocks_urls_and_times_are_not_pointers(tmp_path):
    text = ("```\nb.c:12: error\n```\nhttp://localhost:8080/x.py at 18:25, x:1, 0x1:2, "
            "[a.c](https://example.org/a.c):99, https://example.org/lib/a.c#L99.\n")
    assert _planted(tmp_path, text) == []
