# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 32 (AC144): a failed dashboard start names its cause.

Failure modes:
  W32a  a busy port is "could not open its local port" with no port named, and
        the log has no plain line for it.
  W32b  missing dashboard files say "pages could not be loaded", with no fix.
  W32c  a server that never answers says "run onex dashboard stop" while stop
        says "not running" (the lifecycle already closed it), and the log has
        no cause.
Every test runs real processes in a scratch home; the port is held busy by a
real socket on 127.0.0.1.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from tests.unit.cli.test_dashboard_start_omn26620 import (
    _PORT_TAKEN,
    _cli,
    _plant,
    _said,
    home,
)

__all__ = ["home"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

_MISSING_FILES = """
import pathlib, tempfile
from omnimarket.cli import cli_local
from omnimarket.nodes.node_local_dashboard_serve_effect import bundle
empty = pathlib.Path(tempfile.mkdtemp())
real = bundle.ensure_bundle
cli_local.ensure_bundle = lambda *a, **k: real(
    cache_root=empty / "cache", packaged_root=empty / "none", allow_download=False
)
"""

_NEVER_ANSWERS = """
import socket, time
probe = socket.socket()
probe.bind(("127.0.0.1", 0))
port = probe.getsockname()[1]
probe.close()
print(f"onex dashboard: http://127.0.0.1:{port}/ is serving", flush=True)
time.sleep(120)
"""


def _log(home: Path) -> str:
    return (home / ".onex" / "logs" / "dashboard.log").read_text()


def test_a_busy_port_is_named(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """W32a."""
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        _plant(monkeypatch, _PORT_TAKEN.format(port=port))
        result = _cli("start")
    said = _said(result)
    assert result.exit_code == 1, said
    assert f"port {port} is in use" in said, said
    assert f"port {port} is in use" in _log(home), _log(home)


def test_missing_dashboard_files_say_what_to_run(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W32b."""
    _plant(monkeypatch, _MISSING_FILES)
    result = _cli("start")
    said = _said(result)
    assert result.exit_code == 1, said
    assert "dashboard files are missing" in said, said
    assert "onex update" in said, said
    assert "dashboard files are missing" in _log(home), _log(home)


def test_a_silent_server_is_closed_and_the_cause_is_named(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W32c."""
    started = _plant(monkeypatch, _NEVER_ANSWERS)
    result = _cli("start")
    said = _said(result)
    assert result.exit_code == 1, said
    assert "did not answer" in said, said
    assert "dashboard stop" not in said, said
    assert "nothing is listening on port" in said, said
    assert "did not answer: nothing is listening on port" in _log(home), _log(home)
    assert started[0].poll() is not None, "the silent server was left running"
    assert "not running" in _said(_cli("stop")), "stop should say nothing runs"
