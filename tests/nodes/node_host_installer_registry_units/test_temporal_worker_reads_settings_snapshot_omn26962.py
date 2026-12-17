# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The temporal worker unit reads the host's settings snapshot (OMN-26962).

Measured on a lab host on 2026-12-16: the lane queue plan the worker runs loads umbrella_tickets through the settings store, the
unit's overlay roots held no snapshot directory, so the read fell through to a missing overlay file and the plan exited 69.
The other store-reading units append the overlay store reader's snapshot directory as their last overlay root; so does this one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)
from tests.nodes.node_host_installer_registry_units.test_service_type_unit import (
    linux_host,
)

__all__ = ["linux_host"]

pytestmark = pytest.mark.unit

UNIT = "temporal-worker-systemd"
LABEL = "onex-temporal-worker"
ENTRY = (
    "src/omnimarket/nodes/node_temporal_health_alarm_effect/runtime_temporal_worker.py"
)
SNAPSHOT_ROOT = ".local/state/onex/overlay-store"


def _checkout(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "branch"
    base.make_checkout(path)
    (path / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    (path / ENTRY).write_text("print('tick')\n", encoding="utf-8")
    base._git(["git", "-C", str(path), "add", "-A"], check=True)
    base._git(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "-m",
            "y",
        ],
        check=True,
    )
    revision = base._git(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return path, revision


def test_the_unit_appends_the_snapshot_root_to_its_overlay_roots() -> None:
    appended = load_units()[UNIT]["environment_append_roots"][
        "ONEX_SKILL_OVERLAY_ROOTS"
    ]
    assert appended == ["{home}/" + SNAPSHOT_ROOT]


def _installed_service(tmp_path: Path) -> str:
    path, revision = _checkout(tmp_path)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
            host_name="h-example",
            ledger_host_name="h-example",
            appender_root=str(tmp_path / "appender"),
            marketplace_root=str(tmp_path / "market"),
        )
    )
    assert result.status == "success", result.stderr
    return (tmp_path / "home/.config/systemd/user" / f"{LABEL}.service").read_text(
        encoding="utf-8"
    )


def test_the_rendered_unit_names_the_snapshot_root_after_the_overlays_clone(
    tmp_path: Path,
) -> None:
    service = _installed_service(tmp_path)
    roots = next(
        line.split("ONEX_SKILL_OVERLAY_ROOTS=")[1].split('"')[0]
        for line in service.splitlines()
        if "ONEX_SKILL_OVERLAY_ROOTS=" in line
    ).split(":")
    snapshot = f"{tmp_path}/home/{SNAPSHOT_ROOT}"
    assert snapshot in roots
    assert roots.index(snapshot) > 0
    assert roots[-1] == snapshot


def test_the_rendered_unit_carries_no_store_secret(tmp_path: Path) -> None:
    assert "ONEX_SETTINGS_STORE" not in _installed_service(tmp_path)
