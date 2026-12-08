# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install start check never rewrites the canonical clone's live venv (OMN-19998).

``uv run --frozen`` brings the project's environment to the lock before it runs the module, an in-place, non-atomic
write. The registry unit installer ran its start check that way against the canonical clone, whose ``.venv`` the landing
controller's goal-rule loader imports ``omnibase_core`` from (``uv run --no-sync``), so an install that landed while the
controller ticked left it importing a half-written package: ``ModuleNotFoundError`` on an ``omnibase_core`` module. The
canonical venv is changed only by its declared reconcile path, which is atomic; the start check reads it as it stands.
Where no environment exists yet there is nothing live to protect, so the check builds one.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)

pytestmark = pytest.mark.unit

UNIT = "overlay-env-probe-systemd"


class Calls:
    def __init__(self) -> None:
        self.argv: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.argv.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")


def _check(tmp_path: Path, *, venv: bool, canonical: bool) -> list[str]:
    project = tmp_path / "omni" / "omnimarket"
    if venv:
        (project / ".venv" / "bin").mkdir(parents=True)
        (project / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    else:
        project.mkdir(parents=True)
    request = ModelRegistryUnitsRequest.model_validate(
        {
            "unit": UNIT,
            "home": str(tmp_path / "home"),
            "registry_root": str(tmp_path / "omni"),
            "path_overrides": {
                "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots"),
                "LAB_WORK_HOST_NAME": "h053",
            },
        }
    )
    calls = Calls()
    HandlerRegistryUnits(calls).start_check(
        request,
        load_units()[UNIT],
        "/bin/uv",
        "/bin/python3",
        project,
        canonical=canonical,
    )
    (argv,) = calls.argv
    return argv


def test_a_canonical_project_with_a_venv_is_checked_without_a_sync(
    tmp_path: Path,
) -> None:
    assert "--no-sync" in _check(tmp_path, venv=True, canonical=True)


def test_a_canonical_project_with_no_venv_is_built(tmp_path: Path) -> None:
    """Positive control: the same call syncs when there is no live environment to protect."""
    assert "--no-sync" not in _check(tmp_path, venv=False, canonical=True)


def test_a_project_override_still_syncs(tmp_path: Path) -> None:
    """Positive control: a non-canonical project owns its environment, so its start check keeps syncing."""
    assert "--no-sync" not in _check(tmp_path, venv=True, canonical=False)
