# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-pr-open unit declares the overlay root the settings store is found through (OMN-27785).

The unit's ledger reader node reads its reader overlay through the settings store its process declares: ``ONEX_SETTINGS_STORE_KIND``
and the bootstrap file the store provision node's overlay names, found under ``ONEX_SKILL_OVERLAY_ROOTS``. A unit that names no
root resolves no store, keeps the overlay file in force, and answers its reader ``not-moved`` every tick. The unit declares the root
the way the R3 and R8 scenario units do, may be given another root on install, and refuses a root that is a worktree.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_overlay_root_declared_by_host_table import (
    BREW_PYTHON,
    LINUX_PYTHON,
    OVERLAYS_REPO,
    handler,
    overlays_clone,
    row,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    make_checkout,
    request,
)

UNIT = "lane-pr-open"
ENTRY = "src/omnimarket/nodes/node_lane_pr_open_effect/runtime_lane_pr_open_tick.py"
CLONE = OVERLAYS_REPO.split("/")[1]
ROOTS_ENV = "ONEX_SKILL_OVERLAY_ROOTS"

pytestmark = pytest.mark.unit


def _declares_root(spec: dict[str, object]) -> bool:
    environment = spec.get("environment") or {}
    assert isinstance(environment, dict)
    return (
        environment.get(ROOTS_ENV) == "{overlays_root}"
        and ROOTS_ENV in (spec.get("environment_path_overrides") or [])
        and ROOTS_ENV in (spec.get("environment_refuse_worktree_paths") or [])
    )


def test_the_unit_declares_the_overlay_root_and_refuses_a_worktree_root() -> None:
    assert _declares_root(load_units()[UNIT])


def test_failing_control_a_unit_without_the_declaration_is_detected() -> None:
    spec = copy.deepcopy(load_units()[UNIT])
    spec["environment"].pop(ROOTS_ENV, None)
    assert not _declares_root(spec)


def test_the_rendered_unit_carries_the_declared_overlay_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path in (BREW_PYTHON, LINUX_PYTHON),
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    make_checkout(tmp_path / "omni" / "omnimarket", entry=ENTRY)
    result = handler(
        (row("host-a", **{CLONE: overlays_clone(f"/data/omninode/{CLONE}")}),)
    ).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            host_name="host-a",
            ledger_host_name="host-a",
        )
    )
    assert result.status == "success", result.stderr
    assert f'"{ROOTS_ENV}=/data/omninode/{CLONE}/{CLONE}"' in result.rendered
