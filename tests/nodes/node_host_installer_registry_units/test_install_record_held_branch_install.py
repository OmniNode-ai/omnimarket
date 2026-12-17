# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for install record held and branch_install fields."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)
from tests.nodes.node_host_installer_registry_units.test_overlay_env_probe_unit import (
    _checkout,
    linux_host,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units_systemd import (
    Recorder,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("linux_host")]

__all__ = ["linux_host"]

PROBE_UNIT = "overlay-env-probe-systemd"


def _request(
    tmp_path: Path, project: Path, **fields: object
) -> ModelRegistryUnitsRequest:
    return ModelRegistryUnitsRequest.model_validate(
        {
            "unit": PROBE_UNIT,
            "mode": "install",
            "home": str(tmp_path / "home"),
            "registry_root": str(tmp_path / "omni"),
            "project_path": str(project),
            "path_overrides": {
                "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "skill-roots"),
                "LAB_WORK_HOST_NAME": "lab-host",
            },
            **fields,
        }
    )


def _read_install_record(tmp_path: Path) -> dict:
    """Locate and read the .installed.json file for PROBE_UNIT under .onex_state."""
    state_root = tmp_path / "omni" / ".onex_state"
    matches = list(state_root.glob(f"*/{PROBE_UNIT}.installed.json"))
    assert len(matches) == 1, (
        f"Expected exactly one install record, found {len(matches)}: {matches}"
    )
    return json.loads(matches[0].read_text())


def test_install_record_held_branch_install_keys_present_for_canonical_install(
    tmp_path: Path,
) -> None:
    """A canonical install (no project_path override) records held=False and branch_install=None."""
    project = tmp_path / "branch"
    revision = _checkout(project)
    result = HandlerRegistryUnits(Recorder()).handle(
        _request(tmp_path, project, expected_revision=revision)
    )
    assert result.status == "success", result.stderr

    record = _read_install_record(tmp_path)
    assert "held" in record, f"Missing 'held' key in record: {record}"
    assert "branch_install" in record, (
        f"Missing 'branch_install' key in record: {record}"
    )
    assert record["held"] is False
    assert record["branch_install"] is None


def test_install_record_held_branch_install_records_held_and_branch(
    tmp_path: Path,
) -> None:
    """A held branch install records held=True and the branch_install expiry."""
    project = tmp_path / "branch"
    revision = _checkout(project)
    result = HandlerRegistryUnits(Recorder()).handle(
        _request(
            tmp_path,
            project,
            expected_revision=revision,
            held=True,
            branch_install_expires_at="2099-01-01T00:00:00Z",
        )
    )
    assert result.status == "success", result.stderr

    record = _read_install_record(tmp_path)
    assert record["held"] is True
    assert record["branch_install"]["expires_at"] == "2099-01-01T00:00:00Z"
