# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Linear snapshot unit starts its tick through the host store reader, with the store folder from a setting (OMN-22361).

The unit moves the daily Linear snapshot off the operator Mac onto a Linux pool host. The key is read from the settings
store by the host store reader (never from a key file on the host); the folder it is read from is a request setting
(ONEX_LINEAR_SNAPSHOT_STORE_FOLDER), never spelled in the contract. Every name here is a key name; no value appears.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_delegation_check_probe_bus_env as probe,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

UNIT = "linear-snapshot-systemd"
LABEL = "onex-linear-snapshot"
ENTRY = (
    "src/omnimarket/nodes/node_linear_snapshot_effect/runtime_linear_snapshot_tick.py"
)
MODULE = "omnimarket.nodes.node_linear_snapshot_effect.runtime_linear_snapshot_tick"
FOLDER = "/shared/example-folder"


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def _install(tmp_path: Path, **extra: str) -> tuple[str, str, str]:
    path, revision = probe._checkout(tmp_path, ENTRY)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            host_name="alpha",
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
            marketplace_root=str(tmp_path / "market"),
            **extra,
        )
    )
    service = tmp_path / "home/.config/systemd/user" / f"{LABEL}.service"
    text = service.read_text(encoding="utf-8") if service.exists() else ""
    return result.status, result.stderr, text


def test_the_unit_declares_a_bare_key_and_a_folder_setting_and_no_environment_file() -> (
    None
):
    unit = load_units()[UNIT]
    assert "environment_file" not in unit
    store = unit["store_environment"]
    assert store["names"] == {"LINEAR_API_KEY": "LINEAR_API_KEY"}
    assert store["folder"] == "{snapshot_store_folder}"


def test_the_rendered_service_reads_the_key_from_the_named_folder_and_runs_the_tick(
    tmp_path: Path,
) -> None:
    status, error, service = _install(tmp_path, snapshot_store_folder=FOLDER)
    assert status == "success", error
    assert "EnvironmentFile" not in service
    exec_line = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )
    words = shlex.split(exec_line.removeprefix("ExecStart="))
    assert words[1].endswith("/runtime_host_store_env.py")
    before = words[: words.index("--")]
    assert before[before.index("--folder") + 1] == FOLDER
    assert "LINEAR_API_KEY=LINEAR_API_KEY" in before
    assert MODULE in words[words.index("--") + 1 :]


def test_the_service_starts_the_tick_at_the_registry_root_whose_plans_today_the_lab_fill_reads(
    tmp_path: Path,
) -> None:
    status, error, service = _install(tmp_path, snapshot_store_folder=FOLDER)
    assert status == "success", error
    line = next(row for row in service.splitlines() if row.startswith("ExecStart="))
    words = shlex.split(line.removeprefix("ExecStart="))
    assert words[words.index("--omni-home") + 1].startswith("/")
    assert "ONEX_LINEAR_SNAPSHOT_OUT_DIR" not in service


def test_an_install_naming_no_store_folder_starts_nothing(tmp_path: Path) -> None:
    status, error, service = _install(tmp_path)
    assert status != "success"
    assert "ONEX_LINEAR_SNAPSHOT_STORE_FOLDER" in error
    assert service == ""
