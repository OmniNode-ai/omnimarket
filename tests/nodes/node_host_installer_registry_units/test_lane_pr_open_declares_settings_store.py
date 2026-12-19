# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: lane-pr-open declares a settings store via provision overlay (OMN-27785).

The unit's rendered environment must carry ONEX_SKILL_OVERLAY_ROOTS so that a provision overlay placed under the
first root is discoverable by resolve_declared_overlay_store. The unit also declares the overlay roots variable in
both environment_path_overrides and environment_refuse_worktree_paths.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

UNIT = "lane-pr-open"
ROOTS = "ONEX_SKILL_OVERLAY_ROOTS"
PROVISION_NODE = "node_settings_store_provision_effect"


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def environment_of(
    tmp_path: Path, unit: str, units: dict[str, Any] | None = None, **fields: Any
) -> dict[str, str]:
    """Render the environment for *unit* using the standard request fields."""
    request_fields: dict[str, Any] = {
        "unit": unit,
        "home": str(tmp_path / "home"),
        "registry_root": str(tmp_path / "omni"),
        "workspace_config_root": str(tmp_path / "ws"),
        "plans_path": str(tmp_path / "plans"),
        "marketplace_root": str(tmp_path / "market"),
        "runtime_ssh_host": "lab-runtime",
        "ledger_host_name": "lab-ledger-host",
        "host_name": "lab-host",
    }
    declared = units or load_units()
    overrides = dict(fields.pop("path_overrides", {}))
    if "LAB_WORK_HOST_NAME" in declared[unit].get("environment_path_overrides", []):
        overrides.setdefault("LAB_WORK_HOST_NAME", "lab-host")
    request = ModelRegistryUnitsRequest(
        **{**request_fields, **fields, "path_overrides": overrides}
    )
    handler = HandlerRegistryUnits(
        lambda argv: subprocess.CompletedProcess(argv, 0, "test-user", "")
    )
    return handler.environment(request, declared[unit])


def _declare_provision_overlay(
    tmp_path: Path, rendered_env: dict[str, str], kind: str = "store_in_memory"
) -> None:
    """Build a provision overlay under the first root of the rendered ONEX_SKILL_OVERLAY_ROOTS.

    Creates the folder structure ``<first_root>/node_settings_store_provision_effect/overlay.yaml``
    with a ``bootstrap_file`` key pointing to a bootstrap env file that declares *kind*.
    """
    first_root = Path(rendered_env[ROOTS].split(os.pathsep)[0])
    folder = first_root / PROVISION_NODE
    folder.mkdir(parents=True, exist_ok=True)

    bootstrap = tmp_path / "bootstrap.env"
    bootstrap.write_text(f"ONEX_SETTINGS_STORE_KIND={kind}\n", encoding="utf-8")

    (folder / "overlay.yaml").write_text(
        yaml.safe_dump({"bootstrap_file": str(bootstrap)}), encoding="utf-8"
    )


def test_provision_overlay_under_rendered_roots_resolves_settings_store(
    tmp_path: Path,
) -> None:
    """The real resolve_declared_overlay_store finds the store when a provision overlay
    sits under the first root of the unit's rendered ONEX_SKILL_OVERLAY_ROOTS."""
    from omnimarket.handlers.overlay_store.declared_source import (
        resolve_declared_overlay_store,
    )

    rendered = environment_of(tmp_path, UNIT)
    _declare_provision_overlay(tmp_path, rendered, kind="store_in_memory")

    result = resolve_declared_overlay_store.__wrapped__(rendered)
    assert result is not None


def test_unit_declares_overlay_roots_in_environment_path_overrides() -> None:
    """The unit's declaration lists ONEX_SKILL_OVERLAY_ROOTS in environment_path_overrides."""
    unit = load_units()[UNIT]
    assert ROOTS in unit.get("environment_path_overrides", []), (
        f"{UNIT} must declare {ROOTS} in environment_path_overrides"
    )


def test_unit_declares_overlay_roots_in_environment_refuse_worktree_paths() -> None:
    """The unit's declaration lists ONEX_SKILL_OVERLAY_ROOTS in environment_refuse_worktree_paths."""
    unit = load_units()[UNIT]
    assert ROOTS in unit.get("environment_refuse_worktree_paths", []), (
        f"{UNIT} must declare {ROOTS} in environment_refuse_worktree_paths"
    )


def test_unit_environment_declares_overlay_roots_placeholder() -> None:
    """The unit's environment carries the {overlays_root} placeholder for ONEX_SKILL_OVERLAY_ROOTS."""
    unit = load_units()[UNIT]
    env = unit.get("environment", {})
    assert env.get(ROOTS) == "{overlays_root}", (
        f"{UNIT} environment must declare {ROOTS} as '{{overlays_root}}'"
    )


def test_an_install_naming_no_host_is_refused_not_read_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing control: a host that names no host for the overlay root refuses at install."""
    monkeypatch.delenv("ONEX_LEDGER_HOST_NAME", raising=False)
    path = tmp_path / "branch"
    base.make_checkout(path)
    entry = path / load_units()[UNIT]["entry_file"]
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("print('lane-pr-open')\n", encoding="utf-8")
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
            "entry",
        ],
        check=True,
    )
    revision = base._git(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
        )
    )
    assert result.status != "success"
    assert "ONEX_LEDGER_HOST_NAME" in result.stderr
