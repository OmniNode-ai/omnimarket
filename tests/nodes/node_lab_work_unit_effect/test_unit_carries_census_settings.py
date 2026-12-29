# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab test unit gets the hosted runner's lane census settings (OMN-28713)."""

from __future__ import annotations

import os
from importlib.resources import files
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml

from omnimarket.handlers.bus_binding.node_event_bus_overlay import node_overlay_path
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitRequest,
    WorkKind,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
)
from tests.helpers.lab_test_harness_fakes import REPO, make_origin

pytestmark = pytest.mark.unit

ROOTS = "ONEX_SKILL_OVERLAY_ROOTS"
REGISTRY = "LANE_CENSUS_REGISTRY"
CONFIG_ROOT = "ONEX_WORKSPACE_CONFIG_ROOT"
_PRINT = (
    "import os;"
    f"print('roots=' + os.environ.get('{ROOTS}', ''));"
    f"print('registry=' + os.environ.get('{REGISTRY}', ''))"
)


def _contract(node: str) -> dict[str, dict[str, object]]:
    path = files(f"omnimarket.nodes.{node}") / "contract.yaml"
    data: dict[str, dict[str, object]] = yaml.safe_load(
        path.read_text(encoding="utf-8")
    )
    return data


async def _settings_seen(
    tmp_path: Path, kind: WorkKind, prefix: tuple[str, ...] = ()
) -> dict[str, str]:
    url, sha = make_origin(tmp_path)
    store = AsyncMock()
    store.read.return_value = None
    handler = HandlerLabWorkUnitEffect(
        "host",
        LocalShellLabWorkExecutor(tmp_path / "work", url_base=url),
        settings_store=store,
    )
    receipt = await handler.handle(
        ModelLabWorkUnitRequest(
            work_unit_id="census-settings",
            target_host="host",
            repo=REPO,
            commit_sha=sha,
            argv=[*prefix, "python3", "-c", _PRINT],
            kind=kind,
            timeout_seconds=60,
            lane="lane",
        )
    )
    assert receipt.exit_code == 0, receipt
    return dict(
        line.split("=", 1)
        for line in receipt.output_tail.splitlines()
        if line.startswith(("roots=", "registry="))
    )


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    """A serve process environment: a config root and one other overlay root."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    other = str(tmp_path / "other-root")
    monkeypatch.setenv("OMNI_HOME", str(workspace))
    monkeypatch.setenv(CONFIG_ROOT, str(tmp_path / "config-root"))
    monkeypatch.setenv(ROOTS, other)
    monkeypatch.delenv(REGISTRY, raising=False)
    # Where the census node's overlay sits under the config root.
    registry = node_overlay_path("node_lane_census_effect", workspace)
    assert registry is not None
    assert registry.is_relative_to(tmp_path / "config-root")
    registry.parent.mkdir(parents=True)
    registry.write_text("registry: []\n", encoding="utf-8")
    return registry, other


@pytest.mark.asyncio
async def test_test_unit_gets_both_settings(
    tmp_path: Path, host: tuple[Path, str]
) -> None:
    registry, other = host
    seen = await _settings_seen(tmp_path, "test")
    assert seen["roots"].split(os.pathsep) == [other, str(registry.parent.parent)]
    assert seen["registry"] == str(registry)


@pytest.mark.asyncio
async def test_unit_that_is_not_a_test_run_is_unchanged(
    tmp_path: Path, host: tuple[Path, str]
) -> None:
    _, other = host
    assert await _settings_seen(tmp_path, "lint") == {"roots": other, "registry": ""}


@pytest.mark.asyncio
async def test_config_root_without_the_registry_adds_neither(
    tmp_path: Path, host: tuple[Path, str]
) -> None:
    registry, other = host
    registry.unlink()
    assert await _settings_seen(tmp_path, "test") == {"roots": other, "registry": ""}


@pytest.mark.asyncio
async def test_the_command_own_assignments_win(
    tmp_path: Path, host: tuple[Path, str]
) -> None:
    prefix = ("env", f"{ROOTS}=/given/roots", f"{REGISTRY}=/given/registry")
    seen = await _settings_seen(tmp_path, "test", prefix)
    assert seen == {"roots": "/given/roots", "registry": "/given/registry"}


def test_declared_names_match_the_census_node_contract() -> None:
    declared = _contract("node_lab_work_unit_effect")["test_run"]["lane_census"]
    census = _contract("node_lane_census_effect")["overlay"]
    assert isinstance(declared, dict)
    assert declared["overlay_node"] == census["node"]
    assert declared["roots_env"] == census["roots_env"]
    assert declared["registry_env"] == census["registry_env"]
