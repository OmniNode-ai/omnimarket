# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC36, AC37 and AC45 (OMN-26620): starting the local dashboard.

On an install with real history the dashboard printed its address, upgraded the
store for two minutes, and the start gave up after 15 s with "Dashboard
lifecycle failed". Every test runs real processes in a scratch home.

Failure modes:
  DS1  the address is printed before the dashboard can answer.
  DS2  a start gives up while the store is still being upgraded.
  DS3  a failed start does not say what it tripped on.
  DS4  the server's own error output is lost.
  DS5  doctor does not say where that output is.
  DS6  a dashboard started in the foreground is not seen, is started twice, or
       cannot be stopped.
  DS7  a refused request tells the person to open the printed address.
"""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner, Result

from omnimarket.cli.cli_local import dashboard_command
from omnimarket.inference import local_byok_credential_adapter
from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.local_deployment import tenant_identity
from omnimarket.nodes.node_onex_setup_effect.handlers import (
    handler_setup_dashboard as setup,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
    ModelSetupPlan,
)
from omnimarket.projection import sqlite_database

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

UPDATING = "Updating your local data (first start after an update)…"
LOG = "~/.onex/logs/dashboard.log"
ADDRESS = "onex dashboard: http://127.0.0.1:"

#: The server process: the real command, after what a test plants in it.
_SERVE = """
import sys, time
{plant}
from omnimarket.cli.cli_local import dashboard_command
dashboard_command(args=[], prog_name="onex dashboard")
"""

_SLOW_UPGRADE = """
from omnimarket.models import model_local_install_schema as schema
schema.LOCAL_RUN_STORE_STEPS += (
    ("omn26620_test_slow_step", lambda conn: time.sleep({seconds}), "slept"),
)
"""

_PAGES_MISSING = """
from omnimarket.cli import cli_local
from omnimarket.nodes.node_local_dashboard_serve_effect.bundle import (
    DashboardBundleError,
)
def missing(*a, **k):
    raise DashboardBundleError("planted: /nowhere/pages.tar.gz is absent")
cli_local.ensure_bundle = missing
"""

_PORT_TAKEN = """
from omnimarket.cli import cli_local
cli_local._free_port = lambda host: {port}
"""

_UPGRADE_RAISES = """
from omnimarket.models import model_local_install_schema as schema
def broken(conn):
    raise RuntimeError("planted upgrade fault in /nowhere/store.sqlite")
schema.LOCAL_RUN_STORE_STEPS += (("omn26620_test_broken_step", broken, "broke"),)
"""


def _command(plant: str = "") -> list[str]:
    return [sys.executable, "-c", _SERVE.format(plant=plant)]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A scratch home with an identity, for this process and its servers."""
    scratch = tmp_path / "home"
    (scratch / ".onex").mkdir(parents=True)
    store = scratch / ".omninode" / "delegation" / "delegation.sqlite"
    monkeypatch.setenv("HOME", str(scratch))
    # This process and its servers use the one store under the scratch home; the
    # repo's own fixtures point the defaults at throwaway files.
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", store)
    for module in (local_byok_credential_adapter, tenant_identity):
        monkeypatch.setattr(module, "default_evidence_db_path", lambda: store)
    tenant_identity.reset_local_tenant_identity_cache()
    tenant_identity.mint_local_tenant_identity(db_path=store)
    sqlite_database.reconcile_existing_store(store)
    yield scratch
    record = _owner(scratch)._read()
    if record is not None:
        # A server this process started is its child: end and collect it.
        with contextlib.suppress(ProcessLookupError, ChildProcessError):
            os.kill(record.pid, signal.SIGTERM)
            os.waitpid(record.pid, 0)
    tenant_identity.reset_local_tenant_identity_cache()


def _owner(home: Path) -> setup.HandlerSetupDashboard:
    store = home / ".omninode" / "delegation" / "delegation.sqlite"
    return setup.HandlerSetupDashboard(
        onex_home=home / ".onex", store=LocalByokCredentialStore(db_path=store)
    )


def _plant(monkeypatch: pytest.MonkeyPatch, plant: str) -> list[subprocess.Popen[Any]]:
    """The next dashboard the lifecycle starts runs with ``plant`` in it."""
    started: list[subprocess.Popen[Any]] = []

    class Planted(subprocess.Popen[Any]):
        def __init__(self, args: Any, *rest: Any, **options: Any) -> None:
            if isinstance(args, Sequence) and list(args)[-1:] == ["dashboard"]:
                args = _command(plant)
                started.append(self)
            super().__init__(args, *rest, **options)

    monkeypatch.setattr(setup.subprocess, "Popen", Planted)
    return started


def _cli(*words: str) -> Result:
    return CliRunner().invoke(dashboard_command, list(words))


def _said(result: Result) -> str:
    return " ".join((result.output + result.stderr).split())


def _foreground(home: Path, plant: str = "") -> tuple[subprocess.Popen[str], list[str]]:
    """`onex dashboard` in the foreground, read up to its address line."""
    log = (home / "foreground.err").open("w")
    process = subprocess.Popen(
        _command(plant), stdout=subprocess.PIPE, stderr=log, text=True, cwd=home
    )
    lines: list[str] = []
    assert process.stdout is not None
    while True:
        line = process.stdout.readline()
        if not line:
            raise AssertionError(
                f"no address: {lines} {(home / 'foreground.err').read_text()[-2000:]}"
            )
        lines.append(line.rstrip("\n"))
        if line.startswith(ADDRESS):
            # Collect it when it ends, as a shell would.
            threading.Thread(target=process.wait, daemon=True).start()
            return process, lines


def _end(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=20)


def test_address_printed_only_when_answering(home: Path) -> None:
    """DS1: the first request after the address line is answered."""
    process, lines = _foreground(home, _SLOW_UPGRADE.format(seconds=3))
    try:
        url = lines[-1].split(" ")[2]
        answer = httpx.get(url + "projections", timeout=3, trust_env=False)
        assert answer.status_code == 401
        assert lines[0] == UPDATING, lines
    finally:
        _end(process)


def test_no_upgrade_says_nothing_about_one(home: Path) -> None:
    """DS1: the ordinary start prints the address alone."""
    process, lines = _foreground(home)
    _end(process)
    assert len(lines) == 1, lines


def test_start_waits_for_upgrade(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """DS2: a 20 s upgrade ends in a running dashboard."""
    _plant(monkeypatch, _SLOW_UPGRADE.format(seconds=20))
    result = _cli("start")
    assert result.exit_code == 0, _said(result)
    assert UPDATING in _said(result)
    plan = ModelSetupPlan(workspace=home, components=("dashboard",), action="verify")
    assert _owner(home).observe(plan).status == "success"


def test_start_reports_unfinished_upgrade(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DS2: past the limit the start says the upgrade has not finished."""
    started = _plant(monkeypatch, _SLOW_UPGRADE.format(seconds=60))
    monkeypatch.setattr(setup, "UPGRADE_SECONDS", 3.0, raising=False)
    began = time.monotonic()
    result = _cli("start")
    assert time.monotonic() - began < 45
    assert result.exit_code == 1
    assert "still updating" in _said(result), _said(result)
    assert started[0].poll() is not None


@pytest.mark.parametrize(
    ("fault", "words"),
    [
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 32): the sentence names the fix, `onex update`.
        ("pages", "dashboard files are missing"),
        ("port", "could not open its local port"),
        ("upgrade", "local data could not be updated"),
    ],
)
def test_dashboard_start_failure_names_reason(
    fault: str, words: str, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DS3: each planted failure shows its own reason, in plain words."""
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        plant = {
            "pages": _PAGES_MISSING,
            "port": _PORT_TAKEN.format(port=taken.getsockname()[1]),
            "upgrade": _UPGRADE_RAISES,
        }[fault]
        _plant(monkeypatch, plant)
        result = _cli("start")
    said = _said(result)
    assert result.exit_code == 1, said
    assert words in said, said
    assert LOG in said, said
    for raw in ("lifecycle", "Traceback", "planted", "/nowhere", "Errno", "Error("):
        assert raw not in said, (raw, said)


def test_dashboard_server_errors_are_logged(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DS4: what the server tripped on is in the log, for its owner alone."""
    _plant(monkeypatch, _UPGRADE_RAISES)
    _cli("start")
    log = home / ".onex" / "logs" / "dashboard.log"
    assert "planted upgrade fault" in log.read_text()
    assert log.stat().st_mode & 0o077 == 0


def test_doctor_lists_dashboard_log(home: Path) -> None:
    """DS5: a registered check, shown on the Doctor page.

    Amended 2026-12-06 (OMN-26620 Amendment 23, item 25): the row says whether
    the dashboard runs, not the log's location (it said healthy either way).

    Amended 2026-12-24 (OMN-26620 AC222): while it does not run it is one of the checks of
    parts that are not used, which are one line; a running one has its row."""
    import tomllib

    from omnimarket.nodes.node_onex_setup_effect.doctor_check_dashboard import (
        CheckDashboard,
    )
    from omnimarket.nodes.node_onex_setup_effect.doctor_page import render_doctor_page

    project = Path(__file__).resolve().parents[3] / "pyproject.toml"
    entries = tomllib.loads(project.read_text())["project"]["entry-points"]
    assert entries["onex.doctor"]["dashboard"] == (
        f"{CheckDashboard.__module__}:{CheckDashboard.__name__}"
    )
    found = CheckDashboard().run()
    assert found.name == "Dashboard"
    assert found.message.startswith("Not running."), found.message
    assert str(home) not in found.message
    report = {"total": 1, "passed": 0, "failed": 0, "checks": [found.model_dump()]}
    report["checks"][0]["status"] = found.status.value
    page = "\n".join(render_doctor_page(report))
    assert "1 more check is for a part you do not use" in page, page
    report["checks"][0] |= {"status": "healthy", "message": "Running."}
    page = "\n".join(render_doctor_page(report))
    assert "Dashboard  Running" in page, page


def test_status_sees_foreground_dashboard(home: Path) -> None:
    """DS6."""
    process, _ = _foreground(home)
    try:
        result = _cli("status", "--json")
        assert result.exit_code == 0, _said(result)
        assert f'"pid":"{process.pid}"' in result.output.replace(" ", "")
    finally:
        _end(process)


def test_start_refuses_second_dashboard(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DS6: it says one runs, and starts no second server."""
    process, _ = _foreground(home)
    try:
        started = _plant(monkeypatch, "")
        result = _cli("start")
        assert result.exit_code == 0, _said(result)
        assert "already running" in _said(result), _said(result)
        assert not started
        assert process.poll() is None
    finally:
        _end(process)


@pytest.mark.parametrize("how", ["foreground", "background"])
def test_stop_says_stopped(how: str, home: Path) -> None:
    """DS6: whichever one runs."""
    if how == "foreground":
        process, _ = _foreground(home)
    else:
        assert _cli("start").exit_code == 0
        record = _owner(home)._read()
        assert record is not None
        threading.Thread(target=os.waitpid, args=(record.pid, 0), daemon=True).start()
    try:
        result = _cli("stop")
        assert result.exit_code == 0, _said(result)
        assert _said(result) == "Dashboard stopped."
        if how == "foreground":
            process.wait(timeout=20)
        assert "already" not in _said(_cli("status"))
        assert _cli("status").exit_code == 1
        assert "not running" in _said(_cli("stop"))
    finally:
        if how == "foreground":
            _end(process)


def test_401_names_dashboard_open(home: Path) -> None:
    """DS7."""
    process, lines = _foreground(home)
    try:
        url = lines[-1].split(" ")[2]
        answer = httpx.get(url + "projections", timeout=3, trust_env=False)
        assert answer.status_code == 401
        detail = answer.json()["detail"]
        assert "onex dashboard open" in detail, detail
        assert "printed" not in detail, detail
    finally:
        _end(process)
