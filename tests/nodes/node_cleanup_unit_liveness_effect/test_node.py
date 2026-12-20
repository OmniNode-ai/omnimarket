# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cleanup unit liveness node: its contract topics and its handler's typed result (OMN-26097)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_cleanup_unit_liveness_effect.handlers import (
    handler_cleanup_unit_liveness as module,
)
from omnimarket.nodes.node_cleanup_unit_liveness_effect.models.model_cleanup_unit_liveness import (
    ModelCleanupUnitLivenessRequest,
)

pytestmark = pytest.mark.unit

CONTRACT = yaml.safe_load(
    (Path(module.__file__).resolve().parents[1] / "contract.yaml").read_text(
        encoding="utf-8"
    )
)


def test_the_contract_declares_its_topics() -> None:
    assert CONTRACT["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.cleanup-unit-liveness-requested.v1"
    ]
    assert CONTRACT["terminal_event"] == (
        "onex.evt.omnimarket.cleanup-unit-liveness-completed.v1"
    )


def test_the_result_names_every_dead_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    dead = (("onex-worktree-triage.service", ("stale-condition-dropin",)),)
    monkeypatch.setattr(module, "check_cleanup_units", lambda **_k: dead)
    result = module.HandlerCleanupUnitLiveness().handle(
        ModelCleanupUnitLivenessRequest()
    )
    assert "onex-worktree-triage.service" in result.status_line
    assert result.alarm_lines == (
        "cleanup unit dead: onex-worktree-triage.service (stale-condition-dropin)",
    )


def test_no_dead_unit_reads_none_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "check_cleanup_units", lambda **_k: ())
    result = module.HandlerCleanupUnitLiveness().handle(
        ModelCleanupUnitLivenessRequest()
    )
    assert result.dead == ()
    assert result.status_line == "cleanup units: none dead"
