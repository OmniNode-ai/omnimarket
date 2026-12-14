# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real macOS guard controls; host model traffic is outside this process tree."""

from __future__ import annotations

import errno
import json
import socket
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack, closing
from pathlib import Path

import pytest

from omnimarket.nodes.node_mcp_server_effect.runtime_local_network_guard import (
    MACOS_LOCAL_PROFILE,
    exec_guarded,
)
from tests.agent_performance_review.fixtures import macos_only

pytestmark = pytest.mark.unit

_PROBE = r"""import json, socket, subprocess, sys
allowed, other, port, depth, code = sys.argv[1:]
def attempt(family, address):
    try:
        with socket.socket(family) as s:
            s.settimeout(2)
            s.connect(address)
        return {"connected": True}
    except OSError as exc:
        return {"connected": False, "errno": exc.errno}
def datagram():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"qa", ("127.0.0.1", int(port)))
        return {"connected": True}
    except OSError as exc:
        return {"connected": False, "errno": exc.errno}
result = {"private": attempt(socket.AF_UNIX, allowed),
          "other_unix": attempt(socket.AF_UNIX, other),
          "tcp": attempt(socket.AF_INET, ("127.0.0.1", int(port))),
          "udp": datagram()}
if int(depth):
    result["child"] = json.loads(subprocess.check_output(
        [sys.executable, "-c", code, allowed, other, port, str(int(depth)-1), code],
        text=True, timeout=10))
print(json.dumps(result))
"""


def test_guard_launcher_requires_seatbelt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    fake_exec = Mock(side_effect=OSError("Seatbelt unavailable"))
    monkeypatch.setattr("os.execv", fake_exec)
    socket_path = tmp_path / "control.sock"
    command = [sys.executable, "-m", "omnimarket"]

    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(SystemExit, match="not available on this platform"):
        exec_guarded(command, unix_socket=socket_path)
    fake_exec.assert_not_called()

    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(SystemExit, match="could not start"):
        exec_guarded(command, unix_socket=socket_path)
    executable, argv = fake_exec.call_args.args
    assert executable == argv[0] == "/usr/bin/sandbox-exec"
    assert argv[1:4] == ["-D", f"APR_SOCKET={socket_path.resolve()}", "-p"]
    assert "(deny network-outbound)" in argv[4]
    assert '(path-literal (param "APR_SOCKET"))' in argv[4]
    assert argv[5:] == command


@macos_only
def test_macos_network_guard_child_and_grandchild_controls() -> None:
    # /tmp aliases /private/tmp on macOS. Seatbelt matches canonical paths.
    stop = threading.Event()
    with ExitStack() as stack:
        tmp_path = Path(
            stack.enter_context(
                tempfile.TemporaryDirectory(prefix="apr-", dir="/private/tmp")
            )
        )
        allowed = str((tmp_path / "a.sock").resolve())
        other = str((tmp_path / "b.sock").resolve())
        listeners = []
        for family, address in (
            (socket.AF_UNIX, allowed),
            (socket.AF_UNIX, other),
            (socket.AF_INET, ("127.0.0.1", 0)),
        ):
            listener = stack.enter_context(closing(socket.socket(family)))
            listener.bind(address)
            listener.listen()
            listener.settimeout(0.1)
            listeners.append(listener)

        def accept(listener: socket.socket) -> None:
            while not stop.is_set():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                connection.close()

        threads = [
            threading.Thread(target=accept, args=(s,), daemon=True) for s in listeners
        ]
        for thread in threads:
            thread.start()
        try:
            port = listeners[2].getsockname()[1]
            udp = stack.enter_context(
                closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            )
            udp.bind(("127.0.0.1", port))
            udp.settimeout(2)
            with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as client:
                client.sendto(b"qa", ("127.0.0.1", port))
            assert udp.recv(2) == b"qa"
            # Each denied endpoint must actually be reachable without the guard.
            for family, address in (
                (socket.AF_UNIX, other),
                (socket.AF_INET, ("127.0.0.1", port)),
            ):
                with closing(socket.socket(family)) as client:
                    client.settimeout(2)
                    client.connect(address)
            result = subprocess.run(
                [
                    "/usr/bin/sandbox-exec",
                    "-D",
                    f"APR_SOCKET={allowed}",
                    "-p",
                    MACOS_LOCAL_PROFILE,
                    sys.executable,
                    "-c",
                    _PROBE,
                    allowed,
                    other,
                    str(port),
                    "2",
                    _PROBE,
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            assert result.returncode == 0, f"sandbox unavailable: {result.stderr}"
            observation = json.loads(result.stdout)
            for _ in range(3):
                assert observation["private"]["connected"] is True
                for blocked in ("other_unix", "tcp", "udp"):
                    assert observation[blocked]["connected"] is False
                    assert observation[blocked]["errno"] in (errno.EPERM, errno.EACCES)
                observation = observation.get("child", {})
        finally:
            stop.set()
            for thread in threads:
                thread.join(2)
                assert not thread.is_alive()
