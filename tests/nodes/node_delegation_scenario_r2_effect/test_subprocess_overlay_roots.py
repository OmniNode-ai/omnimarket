# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R2 scenario's onex command line inherits the overlay roots the unit carries (OMN-23172).

Recorded failure: after the unit carried ``ONEX_SKILL_OVERLAY_ROOTS`` the run still ended
``fallback rung 'local-coder' is not declared in tier 'local' (rungs: [])``, because the scenario
runs each command in an environment of only HOME, PATH and the state directory, so the ladder the
child loaded still had no roots.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_delegation_scenario_r2_effect.handlers.handler_scenario_r2 import (
    HandlerSubprocessCommand,
)

pytestmark = pytest.mark.unit

ROOTS_VARIABLE = "ONEX_SKILL_OVERLAY_ROOTS"


def _child_environment(tmp_path: Path, source: dict[str, str]) -> set[str]:
    outcome = HandlerSubprocessCommand(source).run(
        ["/usr/bin/env"], stdin=None, home=tmp_path, timeout_seconds=30
    )
    assert outcome.returncode == 0, outcome.stderr
    return set(outcome.stdout.splitlines())


def test_the_child_inherits_the_overlay_roots(tmp_path: Path) -> None:
    lines = _child_environment(
        tmp_path, {"PATH": "/usr/bin", ROOTS_VARIABLE: "/srv/roots/a"}
    )
    assert f"{ROOTS_VARIABLE}=/srv/roots/a" in lines


def test_failing_control_no_roots_declared_adds_no_variable(tmp_path: Path) -> None:
    lines = _child_environment(tmp_path, {"PATH": "/usr/bin"})
    assert not any(line.startswith(f"{ROOTS_VARIABLE}=") for line in lines)


def _path_entries(tmp_path: Path, source: dict[str, str]) -> list[str]:
    lines = _child_environment(tmp_path, source)
    return (
        next(line for line in lines if line.startswith("PATH="))
        .removeprefix("PATH=")
        .split(":")
    )


def test_the_child_path_drops_the_project_environment_bin(tmp_path: Path) -> None:
    """``uv run`` puts the project's own bin first; its ``onex`` has no ``models`` command (OMN-23172)."""
    venv = "/srv/project/.venv"
    entries = _path_entries(
        tmp_path,
        {"PATH": f"{venv}/bin:/srv/infra/scripts:/usr/bin", "VIRTUAL_ENV": venv},
    )
    assert f"{venv}/bin" not in entries
    assert entries[0] == "/srv/infra/scripts"


def test_failing_control_without_a_virtual_env_the_path_is_kept(tmp_path: Path) -> None:
    entries = _path_entries(tmp_path, {"PATH": "/srv/a/bin:/usr/bin"})
    assert entries == ["/srv/a/bin", "/usr/bin"]
