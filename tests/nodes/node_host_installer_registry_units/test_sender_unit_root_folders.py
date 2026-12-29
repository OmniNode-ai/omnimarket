# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the hook cloud sender installs only with roots that hold what it reads.

``--install`` refuses an overlay root with no ``<id>/overlay.yaml`` directly under it (the clone root in place of
the folder inside it that holds them) and a workspace config root with no YAML under ``config/``, and writes no unit.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsResult,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    BREW_PYTHON,
    Recorder,
    make_checkout,
    plist_of,
    request,
)

pytestmark = pytest.mark.unit

UNIT = "hook-cloud-send"
ROOTS = "ONEX_SKILL_OVERLAY_ROOTS"
CONFIG = "ONEX_WORKSPACE_CONFIG_ROOT"
ENTRY = (
    "src/omnimarket/nodes/node_hook_cloud_send_effect/runtime_hook_cloud_send_tick.py"
)


@pytest.fixture(autouse=True)
def mac_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == BREW_PYTHON,
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def write(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("schema_version: 1\n", encoding="utf-8")


@pytest.fixture
def folders(tmp_path: Path) -> dict[str, Path]:
    """A settings clone and a config owner laid out as the real ones are."""
    make_checkout(tmp_path / "omni" / "omnimarket", entry=ENTRY)
    clone = tmp_path / "settings-clone"
    write(clone / "declared" / "hook_cloud_capture" / "overlay.yaml")
    owner = tmp_path / "owner"
    write(owner / "config" / "lab" / "ci_bus_lanes.yaml")
    (tmp_path / "empty").mkdir()
    return {"clone": clone, "owner": owner, "empty": tmp_path / "empty"}


def install(
    tmp_path: Path, overlay_root: str, config_root: Path, mode: str = "install"
) -> ModelRegistryUnitsResult:
    return HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode=mode,
            workspace_config_root=str(config_root),
            path_overrides={ROOTS: overlay_root},
        )
    )


def installed_plist(tmp_path: Path) -> Path:
    return tmp_path / "home" / "Library/LaunchAgents" / f"ai.omninode.{UNIT}.plist"


def test_roots_that_hold_their_files_install(
    tmp_path: Path, folders: dict[str, Path]
) -> None:
    root = str(folders["clone"] / "declared")
    result = install(tmp_path, root, folders["owner"])
    assert result.status == "success", result.stderr
    env = plist_of(installed_plist(tmp_path).read_text(encoding="utf-8"))[
        "EnvironmentVariables"
    ]
    assert env[ROOTS] == root
    assert env[CONFIG] == str(folders["owner"])


@pytest.mark.parametrize("bad", ["clone", "empty", "absent"])
def test_an_overlay_root_that_holds_no_overlay_is_refused(
    tmp_path: Path, folders: dict[str, Path], bad: str
) -> None:
    root = str(folders.get(bad, tmp_path / bad))
    result = install(tmp_path, root, folders["owner"])
    assert result.status == "failure"
    assert ROOTS in result.stderr
    assert root in result.stderr
    assert not installed_plist(tmp_path).exists()


def test_one_bad_entry_of_a_root_list_is_refused(
    tmp_path: Path, folders: dict[str, Path]
) -> None:
    good = folders["clone"] / "declared"
    result = install(tmp_path, f"{good}:{folders['empty']}", folders["owner"])
    assert result.status == "failure"
    assert str(folders["empty"]) in result.stderr
    assert not installed_plist(tmp_path).exists()


@pytest.mark.parametrize("bad", ["empty", "absent"])
def test_a_workspace_config_root_that_holds_no_config_is_refused(
    tmp_path: Path, folders: dict[str, Path], bad: str
) -> None:
    config_root = folders.get(bad, tmp_path / bad)
    result = install(tmp_path, str(folders["clone"] / "declared"), config_root)
    assert result.status == "failure"
    assert CONFIG in result.stderr
    assert str(config_root) in result.stderr
    assert not installed_plist(tmp_path).exists()
