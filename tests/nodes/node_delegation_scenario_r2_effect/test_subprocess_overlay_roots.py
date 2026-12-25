# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R2 scenario's onex command line carries no overlay roots (OMN-23172).

A customer machine names no overlay root. Since the customer-path readers read the settings store only
(OMN-27465), a fresh home with a root named loads the packaged ladder with an empty ``local`` tier while the lab
overlay's placed backend still names ``local-coder`` as its fallback rung, so every delegation in the child refused
with ``fallback rung 'local-coder' is not declared in tier 'local' (rungs: [])`` (ONEX_CORE_041) and the onboarding
add saved nothing (provider row ``set_up`` false, no models). The same adds pass with no root named.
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


def test_the_child_carries_no_overlay_roots_the_unit_names(tmp_path: Path) -> None:
    lines = _child_environment(
        tmp_path, {"PATH": "/usr/bin", ROOTS_VARIABLE: "/srv/roots/a"}
    )
    assert not any(line.startswith(f"{ROOTS_VARIABLE}=") for line in lines)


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
