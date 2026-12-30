# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""State-writer ExecCondition for the two units that read the PR state file."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.installed_inputs import (
    with_installed_inputs,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

UNITS = ("review-gate-context-probe-systemd", "landing-ready-limit-systemd")


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def units_request(tmp_path: Path, unit_name: str, **kw: Any) -> Any:
    """The shared request helper with only the override these two units declare."""
    overrides = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "skill_roots")}
    return base.request(tmp_path, unit=unit_name, path_overrides=overrides, **kw)


def render(
    tmp_path: Path,
    unit_name: str,
    hosts: Callable[[], ModelLabHostsTable] | None = None,
    **kw: Any,
) -> str:
    service, _timer = HandlerRegistryUnits(base.Recorder(), hosts=hosts).render_systemd(
        units_request(tmp_path, unit_name, **kw),
        load_units()[unit_name],
        tmp_path / "registry",
        "/usr/bin/uv",
        sys.executable,
    )
    return service


def run_condition(service: str) -> int:
    (line,) = [
        row.removeprefix("ExecCondition=")
        for row in service.splitlines()
        if row.startswith("ExecCondition=")
    ]
    return subprocess.run(shlex.split(line), check=False).returncode


def state_path(tmp_path: Path) -> Path:
    root = Path(base.request(tmp_path, unit=UNITS[0]).registry_root)
    return root / ".claude_scratch" / "pr-watcher" / "state.json"


def write_state(tmp_path: Path, age: int) -> None:
    path = state_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC) - timedelta(seconds=age)
    path.write_text(
        json.dumps({"last_tick": stamp.strftime("%Y-%m-%dT%H:%M:%SZ")}),
        encoding="utf-8",
    )


def write_old_ticks(tmp_path: Path) -> None:
    path = state_path(tmp_path).with_name("ticks.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC) - timedelta(seconds=900)
    path.write_text(
        json.dumps({"ts": stamp.strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n",
        encoding="utf-8",
    )


def write_fresh_ticks(tmp_path: Path) -> None:
    path = state_path(tmp_path).with_name("ticks.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC)
    path.write_text(
        json.dumps({"ts": stamp.strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("unit_name", UNITS)
def test_state_writer_fresh_state_starts_despite_old_ticks(
    tmp_path: Path, unit_name: str
) -> None:
    write_old_ticks(tmp_path)
    write_state(tmp_path, 60)
    service = render(
        tmp_path, unit_name, host_name="host-a", watcher_serve_host="host-a"
    )
    assert run_condition(service) == 0


@pytest.mark.parametrize("unit_name", UNITS)
@pytest.mark.parametrize("kind", ["stale", "missing", "invalid", "no_last_tick"])
def test_state_writer_bad_state_skips_despite_fresh_ticks(
    tmp_path: Path, unit_name: str, kind: str
) -> None:
    write_fresh_ticks(tmp_path)
    path = state_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "stale":
        write_state(tmp_path, 900)
    elif kind == "invalid":
        path.write_text("{not json", encoding="utf-8")
    elif kind == "no_last_tick":
        path.write_text(json.dumps({"other": 1}), encoding="utf-8")
    service = render(
        tmp_path, unit_name, host_name="host-a", watcher_serve_host="host-a"
    )
    assert 1 <= run_condition(service) <= 254


@pytest.mark.parametrize("unit_name", UNITS)
def test_state_writer_refuses_second_host(tmp_path: Path, unit_name: str) -> None:
    with pytest.raises(ValueError, match="watcher serve host"):
        render(
            tmp_path,
            unit_name,
            hosts=lambda: _hosts_table("user@address-a"),
            host_name="host-b",
            watcher_serve_host="host-a",
        )


@pytest.mark.parametrize("unit_name", UNITS)
@pytest.mark.parametrize(
    "kw", [{}, {"host_name": "host-a"}, {"watcher_serve_host": "host-a"}]
)
def test_state_writer_refuses_missing_host_inputs(
    tmp_path: Path, unit_name: str, kw: dict[str, str]
) -> None:
    with pytest.raises(ValueError, match="the install needs watcher_serve_host"):
        render(tmp_path, unit_name, **kw)


def _hosts_table(target: str) -> ModelLabHostsTable:
    return ModelLabHostsTable.model_validate(
        {
            "hosts": [
                {"name": "host-a", "target": target},
                {"name": "host-b", "target": "user@address-b"},
            ]
        }
    )


def test_state_writer_user_at_address_matches_lab_table_target(
    tmp_path: Path,
) -> None:
    handler = HandlerRegistryUnits(
        base.Recorder(), hosts=lambda: _hosts_table("address-a")
    )
    service, _timer = handler.render_systemd(
        units_request(
            tmp_path,
            UNITS[0],
            host_name="host-a",
            watcher_serve_host="user@address-a",
        ),
        load_units()[UNITS[0]],
        tmp_path / "registry",
        "/usr/bin/uv",
        sys.executable,
    )
    assert "ExecCondition=" in service


def test_state_writer_user_at_address_rejects_other_row(tmp_path: Path) -> None:
    handler = HandlerRegistryUnits(
        base.Recorder(), hosts=lambda: _hosts_table("address-a")
    )
    with pytest.raises(ValueError, match="watcher serve host"):
        handler.render_systemd(
            units_request(
                tmp_path,
                UNITS[0],
                host_name="host-b",
                watcher_serve_host="user@address-a",
            ),
            load_units()[UNITS[0]],
            tmp_path / "registry",
            "/usr/bin/uv",
            sys.executable,
        )


def test_state_writer_with_installed_inputs_recovers_serve_host(
    tmp_path: Path,
) -> None:
    unit = load_units()[UNITS[0]]
    request = base.request(tmp_path, unit=UNITS[0], host_name="host-a")
    unit_dir = Path(request.home) / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / f"{unit['label']}.service").write_text(
        "[Service]\nEnvironment=ONEX_PR_WATCHER_SERVE_HOST=host-a\n",
        encoding="utf-8",
    )
    recovered = with_installed_inputs(request, unit)
    assert recovered.watcher_serve_host == "host-a"


@pytest.mark.parametrize("unit_name", UNITS)
def test_state_writer_install_keeps_serve_host_for_a_later_status(
    tmp_path: Path, unit_name: str
) -> None:
    checkout = tmp_path / "branch"
    base.make_checkout(checkout)
    module = load_units()[unit_name]["module"]
    entry = checkout / "src" / f"{module.replace('.', '/')}.py"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("print('tick')\n", encoding="utf-8")
    git = [
        "git",
        "-C",
        str(checkout),
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t.invalid",
    ]
    base._git([*git, "add", "-A"], check=True)
    base._git([*git, "commit", "-q", "-m", "entry"], check=True)
    revision = base._git(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    handler = HandlerRegistryUnits(base.Recorder())
    project: dict[str, Any] = {
        "project_path": str(checkout),
        "expected_revision": revision,
        "host_name": "host-a",
    }

    installed = handler.handle(
        units_request(
            tmp_path,
            unit_name,
            mode="install",
            watcher_serve_host="host-a",
            **project,
        )
    )
    assert installed.status == "success", installed.stderr

    status = handler.handle(
        units_request(tmp_path, unit_name, mode="status", **project)
    )
    label = load_units()[unit_name]["label"]
    service = Path(tmp_path) / "home" / ".config/systemd/user" / f"{label}.service"
    assert "ONEX_PR_WATCHER_SERVE_HOST=host-a" in service.read_text(encoding="utf-8")
    assert f"UNIT TEXT IN SYNC {service}" in status.stdout, status.stdout
