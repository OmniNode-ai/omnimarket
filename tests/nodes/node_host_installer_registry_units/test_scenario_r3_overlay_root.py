# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R3 scenario unit pins the overlay root the delegation code budget overlay is found under (OMN-23182).

Since the local input limits became overlay values (no packaged number), a delegation run on a host whose process names no
overlay root builds a local tier with no rungs, and every dispatch ends ``provider_error`` with no attempt. R3 drives the
delegation skill handler, so its unit declares the root the way the R8 unit does, may be given another root on install,
and refuses a root that is a worktree.
"""

from __future__ import annotations

import copy

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

UNIT = "scenario-r3-systemd"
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
