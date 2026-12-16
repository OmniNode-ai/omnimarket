# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27098: the goal's ticket rule loads from the declared roots only; a stale copy listed first is refused by name.

The overlay roots resolver puts the store root and the canonical overlay-store clones ahead of the declared roots, so a stale
copy there overrode the declared rule (99 roots read where the store held 178). Both readers of the rule, the throughput
tick's work-state read and ``load_goal_ticket_rule``, return the declared roots on every read and print one line naming
each root they refuse. Each refusal has its positive control.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.goal_scope_overlay import (
    GOAL_RULE_OVERLAY_ID,
    load_goal_ticket_rule,
)
from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.model_factory_floor_input import ModelGoalTicketRoots
from omnimarket.nodes.node_goal_scope_admission_compute.tests.test_goal_scope_overlay_store_first import (
    put,
    rule_text,
)
from omnimarket.nodes.node_overlay_roots_resolve_effect.handlers.handler_overlay_roots_resolve import (
    contract_config,
)
from omnimarket.nodes.node_work_state_projection_effect.runtime_work_state import (
    _read_yaml_overlay,
)

pytestmark = pytest.mark.unit

DECLARED_ROOTS = tuple(f"OMN-{n}" for n in range(1000, 1178))
STALE_ROOTS = DECLARED_ROOTS[:99]


def _hosts(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """A registry whose canonical overlay-store clone holds a stale rule, and the one declared root that holds the full rule."""
    registry = tmp_path / "registry"
    registry.mkdir()
    stale = tmp_path / contract_config()["canonical_clone_relpaths"][0]
    put(stale, GOAL_RULE_OVERLAY_ID, rule_text(*STALE_ROOTS))
    declared = tmp_path / "declared"
    put(declared, GOAL_RULE_OVERLAY_ID, rule_text(*DECLARED_ROOTS))
    environ = {
        "ONEX_SKILL_OVERLAY_ROOTS": str(declared),
        "OMNIBASE_PATH": str(registry),
        "HOME": str(tmp_path / "no-home"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-config"),
    }
    return environ, stale


def test_goal_scope_stale_root_first_load_returns_declared_roots_and_names_the_stale_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, stale = _hosts(tmp_path)
    rule = load_goal_ticket_rule(environ)
    assert rule is not None
    assert len(rule.roots) == 178
    assert rule.roots == set(DECLARED_ROOTS)
    refusals = [
        line for line in capsys.readouterr().err.splitlines() if str(stale) in line
    ]
    assert len(refusals) == 1
    assert GOAL_RULE_OVERLAY_ID in refusals[0]


def test_goal_scope_stale_root_first_tick_read_returns_declared_roots(
    tmp_path: Path,
) -> None:
    environ, _ = _hosts(tmp_path)
    doc = _read_yaml_overlay(
        GOAL_RULE_OVERLAY_ID, "NO_SUCH_FILE_ENV", environ, declared_only=True
    )
    assert doc is not None
    assert len(doc["ticket_roots"]) == 178


def test_goal_scope_stale_root_first_ten_reads_through_both_loaders_return_178(
    tmp_path: Path,
) -> None:
    environ, _ = _hosts(tmp_path)
    for _ in range(10):
        rule = load_goal_ticket_rule(environ)
        doc = _read_yaml_overlay(
            GOAL_RULE_OVERLAY_ID, "NO_SUCH_FILE_ENV", environ, declared_only=True
        )
        assert rule is not None
        assert len(rule.roots) == 178
        assert doc is not None
        assert len(doc["ticket_roots"]) == 178


def test_goal_scope_stale_root_first_control_a_copy_under_a_declared_root_is_read_and_not_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    declared = tmp_path / "declared"
    put(declared, GOAL_RULE_OVERLAY_ID, rule_text("OMN-1", "OMN-2"))
    environ = {"ONEX_SKILL_OVERLAY_ROOTS": str(declared), "HOME": str(tmp_path / "h")}
    rule = load_goal_ticket_rule(environ)
    assert rule is not None
    assert rule.roots == {"OMN-1", "OMN-2"}
    assert capsys.readouterr().err == ""


def test_goal_scope_stale_root_first_floor_read_returns_declared_roots_ten_times(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The factory floor's read of the rule goes through ``load_structured_overlay`` and refuses the stale copy too."""
    environ, stale = _hosts(tmp_path)
    for _ in range(10):
        roots = load_structured_overlay(
            GOAL_RULE_OVERLAY_ID,
            ModelGoalTicketRoots,
            environ,
            file_env="NO_SUCH_FILE_ENV",
            declared_only=True,
        ).ticket_roots
        assert len(roots) == 178
    refusals = [
        line for line in capsys.readouterr().err.splitlines() if str(stale) in line
    ]
    assert len(refusals) == 1
