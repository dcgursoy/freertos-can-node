# SPDX-License-Identifier: MIT
"""The lock on the SocketCAN interface (fcn_tools.bus.socketcan_lock): everything on the machine
that uses the interface for a test or a bench holds an exclusive flock() on one file while it
does, so that two of them never use the interface at the same time. Each holder is checked
here from outside, the way the others see it: while it uses the interface, a shared flock() of
the lock file on a description of its own is refused; before (when the file may not exist yet)
and after, it is not. A shared probe conflicts only with an exclusive holder, so a holder that
took a shared lock, which would let two of them in at once, reads as not holding it.

The file is "fcn-test-<interface>.lock" in Python's temporary directory, the first of TMPDIR,
TEMP and TMP that names a directory Python can create a file in, else /tmp: Python tries each
and passes over one where that fails, a read-only directory for one (and goes on to /var/tmp
when /tmp is not writable either). It is written out here rather than taken from
socketcan_lock_path(), because others name it on their own: tests/platform/test_can_backend.c
takes it around its SocketCAN tests; docs/wsl-vcan.md tells a person to run
`flock /tmp/fcn-test-vcan0.lock ...` around anything else that sends on the interface, and
scripts/vcan-up.sh does the same for its --verify. A lock on any other file would exclude none
of them. The C tests are not run here, so the last test reads their file: its
lock_interface() must build that path, take an exclusive flock() and return still holding it,
and each SocketCAN test must call it before it opens a socket. The last test also checks that
the two documents still name that file.

Every test that takes the lock points TMPDIR at its own directory and uses an interface name
of its own, which need not exist: the lock is taken on a file and does not touch the interface.
So a test never waits for, or holds up, a real run on vcan0, and a holder that ignores TMPDIR
is caught. The last test takes no lock; it only reads.
"""
from __future__ import annotations

import fcntl
import re
import tempfile
from pathlib import Path

import pytest

from fcn_tools import bus as bus_module
from fcn_tools import paths, runner

INTERFACE = "fcnlock0"


@pytest.fixture
def lock_file(tmp_path, monkeypatch) -> Path:
    """The file the lock of INTERFACE has to be taken on, with TMPDIR set to the test's own
    directory and the interface reported as up."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)  # gettempdir() reads TMPDIR again
    monkeypatch.setattr(bus_module, "socketcan_available", lambda interface: True)
    return tmp_path / f"fcn-test-{INTERFACE}.lock"


def _held(path: Path) -> bool:
    """True if someone holds an exclusive flock() of `path`. The probe opens the file on a
    description of its own, as test_can_backend.c and the flock command do, and asks for a
    shared lock, which only an exclusive holder refuses: an exclusive probe would be refused by
    a shared holder as well, and so would not tell the two apart."""
    if not path.exists():
        return False
    with open(path, "a") as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(probe, fcntl.LOCK_UN)
    return False


@pytest.fixture
def harness_lock_file(lock_file, monkeypatch, transport) -> Path:
    """lock_file, with tests/conftest.py's SocketCAN tests on INTERFACE, as if
    FCN_TEST_CAN_INTERFACE named it. The interface is set in the globals of _transport itself,
    which are those of can_spec as well: tests/system and tests/target have a conftest.py too,
    none of the three is in a package, so sys.modules["conftest"] is whichever pytest imported
    last. `transport` is the contextmanager wrapper, whose globals are contextlib's."""
    monkeypatch.setitem(transport.__wrapped__.__globals__, "SOCKETCAN_INTERFACE", INTERFACE)
    return lock_file


def test_the_system_tests_hold_the_lock_while_they_use_the_interface(harness_lock_file,
                                                                    transport):
    # tests/conftest.py's _transport, behind can_spec and the session-wide `transport` fixture.
    assert not _held(harness_lock_file)
    with transport("socketcan", None) as spec:
        assert spec == f"socketcan:{INTERFACE}"
        assert _held(harness_lock_file)
    assert not _held(harness_lock_file)


class TestCanSpec:
    """can_spec itself, which nearly every SocketCAN system test takes, run with its "socketcan"
    parameter: one that named the interface without going through _transport would leave all of
    them without the lock, and the test above, which calls _transport directly, would not see
    it. INTERFACE and TMPDIR have to be in place before can_spec starts, so an autouse fixture
    sets them: pytest sets those up before the other fixtures of their scope, can_spec among
    them. The test checks that can_spec got INTERFACE, so a change in that order does not pass
    unseen: the test would fail after holding the real interface's lock while it ran (or be
    skipped, on a machine without that interface)."""

    @pytest.fixture(autouse=True)
    def before_can_spec(self, harness_lock_file):
        yield
        # Torn down after can_spec, which was set up after this fixture.
        assert not _held(harness_lock_file), "can_spec kept the lock after the test"

    @pytest.mark.parametrize("can_spec", ["socketcan"], indirect=True)
    def test_can_spec_holds_the_lock_while_the_test_runs(self, harness_lock_file, can_spec):
        assert can_spec == f"socketcan:{INTERFACE}"
        assert _held(harness_lock_file), "can_spec handed out the interface without its lock"


def test_a_bench_holds_the_lock_for_its_whole_session(lock_file, tmp_path):
    session = runner.Session(tmp_path / "w", "socketcan", interface=INTERFACE)
    assert not _held(lock_file)
    with session:
        assert session.can_spec == f"socketcan:{INTERFACE}"
        assert _held(lock_file)
    assert not _held(lock_file)


def test_the_lock_is_the_file_the_other_holders_name(lock_file):
    assert not _held(lock_file)
    with bus_module.socketcan_lock(INTERFACE):
        assert _held(lock_file)
    assert not _held(lock_file)


def test_the_c_tests_lock_that_file_and_the_docs_name_it(monkeypatch):
    # They cannot call socketcan_lock_path(), so what they say is read here. Without any of
    # the three variables the Python side picks /tmp, the directory the docs write out.
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tempfile, "tempdir", None)
    assert bus_module.socketcan_lock_path("vcan0") == Path("/tmp/fcn-test-vcan0.lock")

    c_test = (paths.REPO_ROOT / "tests" / "platform" / "test_can_backend.c").read_text()
    found = re.search(r"^static int lock_interface\(.*?^\}", c_test, re.M | re.S)
    assert found, "lock_interface() is no longer in test_can_backend.c"
    lock_interface = found.group(0)

    # Where: the first of the three variables that names a directory it can create a file in,
    # else /tmp. Matched up to whitespace, so that clang-format may rewrap these lines.
    def spaced(*tokens: str) -> str:
        return r"\s*".join(re.escape(token) for token in tokens)

    where = {
        "the variables, in Python's order":
            spaced('variables[]', '=', '{"TMPDIR",', '"TEMP",', '"TMP"};'),
        "/tmp as the default": spaced('const char *directory', '=', '"/tmp";'),
        "only a directory it can create a file in is taken":
            spaced('S_ISDIR(', 'info.st_mode)', '&&', '(access(', 'value,', 'W_OK', '|', 'X_OK)',
                   '==', '0))', '{', 'directory', '=', 'value;', 'break;'),
        "the file name": spaced('"%s/fcn-test-%s.lock",', 'directory,', 'interface)'),
    }
    for what, pattern in where.items():
        assert re.search(pattern, lock_interface), f"lock_interface() changed {what}"

    # What: an exclusive lock, kept when the function returns; tearDown() releases it. A
    # shared lock would let two tests in at once, and one released here would exclude no one.
    assert re.search(spaced("TEST_ASSERT_EQUAL_INT_MESSAGE(", "0,", "flock(", "fd,", "LOCK_EX)",
                            ",", "path);", "return", "fd;", "}") + r"\Z", lock_interface), \
        "lock_interface() no longer ends by taking LOCK_EX and returning the descriptor"
    for other in ("LOCK_SH", "LOCK_UN", "close("):
        assert other not in lock_interface, f"lock_interface() calls {other}"

    for doc in ("docs/wsl-vcan.md", "scripts/vcan-up.sh"):
        assert "flock /tmp/fcn-test-vcan0.lock " in (paths.REPO_ROOT / doc).read_text(), doc

    # Each C test that opens a socket on the interface, or sends on it, takes the lock first:
    # a socket opened before it would collect what the test holding the interface sends. The
    # helpers that do either (open_or_ignore() opens a backend, open_raw() and send_raw() a raw
    # socket) count as such a call, so that a test which uses only them is checked too.
    tests = re.findall(r"^static void (test_\w+)\(void\)\n\{\n(.*?)^\}", c_test, re.M | re.S)
    calls = ("can_backend_socketcan_open(", "open_or_ignore(", "open_raw(", "send_raw(")
    on_the_interface = 0
    for name, body in tests:
        uses = [body.find(call) for call in calls]
        uses = [at for at in uses if at >= 0]
        if uses:
            on_the_interface += 1
            locked = body.find("s_interface_lock = lock_interface(interface);")
            assert 0 <= locked < min(uses), name
    assert on_the_interface >= 2
