# SPDX-License-Identifier: MIT
"""fcn_tools.qemu, the harness of the target tests, without QEMU: the command line of one
power-on (UART1 to a file, or a TCP client of a listener), the flash file's pad and trim (and
the stray store a trim refuses), and the board's run, QMP and power-off against a stand-in for
qemu-system-arm made here, a script that writes its console line to the UART0 file, connects
UART1's socket and answers QMP as QEMU does. QEMU itself runs in tests/target
(test_qemu_cm3.py: the same socket arguments against the real QEMU)."""
from __future__ import annotations

import os
import socket
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from fcn_tools import flash as flash_format
from fcn_tools import qemu


def test_the_command_line_of_one_power_on():
    assert qemu.command("boot.elf", "/t/flash.bin", "/t/uart0.log", "/t/uart1.bin", "/t/qmp") == [
        "qemu-system-arm", "-M", "mps2-an385,memory-backend=fl",
        "-object", "memory-backend-file,id=fl,size=16M,mem-path=/t/flash.bin,share=on",
        "-kernel", "boot.elf", "-display", "none", "-monitor", "none",
        "-serial", "file:/t/uart0.log", "-serial", "file:/t/uart1.bin",
        "-qmp", "unix:/t/qmp,server=on,wait=off"]
    line = qemu.command("b", "f", "u0", "u1", "q")
    # Every reset restarts the bootloader in the same process, at the host's speed.
    assert "-no-reboot" not in line and "-icount" not in line
    assert "-device" not in line                     # nothing but the bootloader is loaded
    # A path object names the file as a string does.
    assert qemu.command("b", "f", "u0", Path("u1"), "q") == line


def test_uart1_can_be_a_tcp_client_of_a_listener():
    socket_args = qemu.uart1_socket(29999)
    assert socket_args == [
        "-chardev", "socket,id=u1,host=127.0.0.1,port=29999,server=off,nodelay=on",
        "-serial", "chardev:u1"]
    assert qemu.uart1_socket(5, host="::1")[1].startswith("socket,id=u1,host=::1,port=5,")
    file_line = qemu.command("boot.elf", "/t/flash.bin", "/t/uart0.log", "/t/uart1.bin", "/t/qmp")
    socket_line = qemu.command("boot.elf", "/t/flash.bin", "/t/uart0.log", socket_args, "/t/qmp")
    # In place of UART1's file, and after UART0's -serial: the order of -serial is that of the
    # UARTs. Everything else as before.
    at = file_line.index("file:/t/uart1.bin") - 1
    assert socket_line == file_line[:at] + socket_args + file_line[at + 2:]
    assert socket_line.index("file:/t/uart0.log") < socket_line.index("chardev:u1")
    # No -serial would leave UART1 unconnected, two would shift into UART2.
    for wrong in (["-chardev", "socket,id=u1"], socket_args + ["-serial", "null"]):
        with pytest.raises(ValueError, match="exactly one -serial"):
            qemu.command("b", "f", "u0", wrong, "q")


def test_pad_and_trim_the_flash_file(tmp_path):
    path = tmp_path / "flash.bin"
    device = bytes(range(256)) * (flash_format.SIZE // 256)
    path.write_bytes(device)
    qemu.pad_flash(path)
    data = path.read_bytes()
    assert len(data) == qemu.FILE_SIZE and data[:flash_format.SIZE] == device
    assert data[flash_format.SIZE:] == b"\xff" * (qemu.FILE_SIZE - flash_format.SIZE)
    qemu.pad_flash(path)                                       # 16 MiB already: unchanged
    assert path.stat().st_size == qemu.FILE_SIZE
    qemu.trim_flash(path)
    assert path.read_bytes() == device
    qemu.trim_flash(path)                                      # the device already: unchanged
    assert path.read_bytes() == device


def test_trim_refuses_a_store_beyond_the_device_and_other_sizes(tmp_path):
    path = tmp_path / "flash.bin"
    data = bytearray(b"\xff" * qemu.FILE_SIZE)
    data[flash_format.SIZE + 0x10] = 0
    path.write_bytes(bytes(data))
    with pytest.raises(ValueError, match=r"byte 0x202010 \(CPU 0x21202010\)"):
        qemu.trim_flash(path)
    assert path.stat().st_size == qemu.FILE_SIZE               # unchanged
    path.write_bytes(b"\xff" * 1000)
    with pytest.raises(ValueError, match="1000 bytes"):
        qemu.trim_flash(path)
    with pytest.raises(ValueError, match="1000 bytes"):
        qemu.pad_flash(path)


FAKE_QEMU = textwrap.dedent('''\
    import json, os, socket, sys, time
    args = sys.argv[1:]
    serial = [a[5:] for a in args if a.startswith("file:")]
    qmp = [a for a in args if a.startswith("unix:")][0][5:].split(",")[0]
    mem = [a for a in args if "mem-path=" in a][0].split("mem-path=")[1].split(",")[0]
    log = os.path.join(os.path.dirname(serial[0]), "fake-qmp.log")
    chardev = [a for a in args if a.startswith("socket,")]
    if chardev:  # a TCP client, as QEMU: connect before the guest runs, or fail to start
        options = dict(o.split("=", 1) for o in chardev[0].split(",")[1:])
        try:
            uart1 = socket.create_connection((options["host"], int(options["port"])))
        except OSError as error:
            sys.exit("Failed to connect to %s:%s: %s" % (options["host"], options["port"], error))
        uart1.sendall(b"\\x00")
    with open(serial[0], "a") as uart:
        uart.write("boot: starting, flash %d bytes\\n" % os.path.getsize(mem))
        uart.flush()
        if os.environ.get("FAKE_EXIT"):
            uart.write("boot: leaving\\n")
            uart.flush()
            sys.exit(int(os.environ["FAKE_EXIT"]))
        time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
        uart.write("payload good: running\\n")
        uart.flush()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(qmp)
    server.listen(1)
    while True:
        conn, _ = server.accept()
        stream = conn.makefile("rw")
        stream.write(json.dumps({"QMP": {"version": {}}}) + "\\n"); stream.flush()
        for line in stream:
            command = json.loads(line)
            name = command["execute"]
            with open(log, "a") as names:
                names.write(name + "\\n")
            stream.write(json.dumps({"event": "STOP"}) + "\\n")
            if name == "memsave":
                a = command["arguments"]
                with open(a["filename"], "wb") as out:
                    out.write(bytes([a["val"] & 0xFF]) * a["size"])
            if name == "nonsense":
                stream.write(json.dumps({"error": {"class": "CommandNotFound"}}) + "\\n")
            else:
                stream.write(json.dumps({"return": {}}) + "\\n")
            stream.flush()
            if name == "quit":
                sys.exit(0)
        conn.close()
''')


@pytest.fixture
def fake(tmp_path) -> str:
    script = tmp_path / "fake-qemu"
    script.write_text(f"#!{sys.executable}\n" + FAKE_QEMU)
    script.chmod(0o755)
    return str(script)


def device_file(tmp_path: Path) -> Path:
    path = tmp_path / "flash.bin"
    path.write_bytes(b"\xff" * flash_format.SIZE)
    return path


def test_run_until_a_line_then_power_off(tmp_path, fake):
    flash = device_file(tmp_path)
    result = qemu.run("boot.elf", flash, tmp_path / "run", 20, until=r"^payload good: running$",
                      qemu=fake)
    assert result.ended == "matched" and result.returncode is None
    assert result.match.group(0) == "payload good: running"
    # QEMU saw the 16 MiB file; afterwards it is the device again, for fcn_flash.
    assert f"flash {qemu.FILE_SIZE} bytes" in result.uart0
    assert flash.stat().st_size == flash_format.SIZE
    assert (tmp_path / "run" / "qemu.log").read_text().startswith("$ " + fake)


def test_run_ends_by_timeout_or_by_qemu(tmp_path, fake, monkeypatch):
    flash = device_file(tmp_path)
    monkeypatch.setenv("FAKE_DELAY", "30")
    late = qemu.run("boot.elf", flash, tmp_path / "late", 0.5, until="payload good", qemu=fake)
    assert late.ended == "timeout" and "payload good" not in late.uart0
    assert flash.stat().st_size == flash_format.SIZE
    monkeypatch.setenv("FAKE_EXIT", "3")
    ended = qemu.run("boot.elf", flash, tmp_path / "exit", 20, until="never", qemu=fake)
    assert (ended.ended, ended.returncode) == ("exited", 3)
    assert ended.uart0.endswith("boot: leaving\n")


def test_qmp_stop_memsave_and_quit(tmp_path, fake):
    flash = device_file(tmp_path)
    board = qemu.Board("boot.elf", flash, tmp_path / "board", qemu=fake)
    with board:
        assert board.wait_for("payload good", 20).ended == "matched"
        board.stop()
        assert board.memsave(0x2001DF42, 16, tmp_path / "stack.bin") == b"\x42" * 16
        with board.qmp() as q, pytest.raises(qemu.QmpError, match="CommandNotFound"):
            q.execute("nonsense")
        assert board.quit() == 0
        assert not board.running()
    assert flash.stat().st_size == flash_format.SIZE


def test_cont_lets_a_stopped_board_run_again(tmp_path, fake):
    board = qemu.Board("boot.elf", device_file(tmp_path), tmp_path / "board", qemu=fake)
    with board:
        assert board.wait_for("payload good", 20).ended == "matched"
        board.stop()
        board.cont()
        sent = (tmp_path / "board" / "fake-qmp.log").read_text().split()
    assert sent == ["qmp_capabilities", "stop", "qmp_capabilities", "cont"]


def test_a_board_with_uart1_on_a_socket_leaves_uart1_bin_to_the_other_end(tmp_path, fake):
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(20)
    work = tmp_path / "board"
    work.mkdir()
    (work / "uart1.bin").write_bytes(b"the bridge's copy")
    socket_args = qemu.uart1_socket(listener.getsockname()[1])
    board = qemu.Board("boot.elf", device_file(tmp_path), work, qemu=fake, uart1=socket_args)
    assert board.command() == qemu.command("boot.elf", device_file(tmp_path), work / "uart0.log",
                                           socket_args, board.qmp_path, fake)
    with listener, board:
        conn, _ = listener.accept()                  # the stand-in connects as QEMU does
        with conn:
            assert conn.recv(1) == b"\x00"
        assert board.wait_for("payload good", 20).ended == "matched"
    assert (work / "uart1.bin").read_bytes() == b"the bridge's copy"
    # Without `uart1` the board owns the file, and each run starts it empty, as before.
    with qemu.Board("boot.elf", device_file(tmp_path), work, qemu=fake) as plain:
        assert "file:" + str(work / "uart1.bin") in plain.command()
        assert plain.wait_for("payload good", 20).ended == "matched"
    assert (work / "uart1.bin").read_bytes() == b""


def test_qmp_reports_no_server(tmp_path):
    with pytest.raises(qemu.QmpError, match="cannot connect"):
        qemu.Qmp(tmp_path / "none", timeout=0.2).connect()
    with pytest.raises(qemu.QmpError, match="not connected"):
        qemu.Qmp(tmp_path / "none").execute("stop")


def test_qmp_skips_events_and_needs_a_greeting(tmp_path):
    path = str(tmp_path / "q")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(1)

    def serve() -> None:
        conn, _ = server.accept()
        conn.sendall(b'{"hello": 1}\n')
        conn.close()

    thread = threading.Thread(target=serve)
    thread.start()
    with pytest.raises(qemu.QmpError, match="no QMP greeting"):
        qemu.Qmp(path, timeout=5).connect()
    thread.join()
    server.close()
    os.unlink(path)


def test_a_board_starts_once(tmp_path, fake):
    board = qemu.Board("boot.elf", device_file(tmp_path), tmp_path / "b", qemu=fake)
    with board:
        with pytest.raises(RuntimeError, match="running already"):
            board.start()
    assert not board.running()
    assert board.kill() is None                                # powered off already: nothing to do
