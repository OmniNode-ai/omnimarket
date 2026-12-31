# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation gate lane check refuses a nightly that lets stability gate dev."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_delegation_gate_lane_check_effect.handlers.handler_delegation_gate_lane_check import (
    NIGHTLY,
    HandlerDelegationGateLaneCheck,
)
from omnimarket.nodes.node_delegation_gate_lane_check_effect.models.model_delegation_gate_lane_check import (
    ModelDelegationGateLaneCheckRequest,
    ModelDelegationGateLaneCheckResult,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]


def _judge(root: Path) -> ModelDelegationGateLaneCheckResult:
    return HandlerDelegationGateLaneCheck().handle(
        ModelDelegationGateLaneCheckRequest(repo_root=str(root))
    )


def _mutated(tmp_path: Path, mutate: Callable[[dict[str, Any]], object]) -> Path:
    document = yaml.safe_load((REPO_ROOT / NIGHTLY).read_text(encoding="utf-8"))
    mutate(document["jobs"]["golden-tasks"])
    target = tmp_path / NIGHTLY
    target.parent.mkdir(parents=True)
    target.write_text(yaml.safe_dump(document), encoding="utf-8")
    return tmp_path


def _legs(job: dict[str, Any]) -> list[dict[str, Any]]:
    legs: list[dict[str, Any]] = job["strategy"]["matrix"]["include"]
    return legs


def test_the_repository_is_admitted() -> None:
    result = _judge(REPO_ROOT)
    assert result.violations == ()
    assert result.exit_code == 0
    assert result.status == "success"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda job: _legs(job)[0].update(lane="other"),
        lambda job: _legs(job)[1].update(alarm_only=False),
        lambda job: _legs(job)[1].update(alarm_only="true"),
        lambda job: _legs(job)[1].update(lane="dev"),
        lambda job: _legs(job).pop(0),
        lambda job: _legs(job).pop(1),
        lambda job: job.pop("continue-on-error"),
        lambda job: job["env"].update(ONEX_E2E_LANE="other"),
        lambda job: job.pop("strategy"),
    ],
    ids=[
        "gating-leg-off-dev",
        "stability-leg-gates",
        "alarm-flag-not-boolean",
        "alarm-leg-on-dev",
        "no-gating-leg",
        "no-alarm-leg",
        "alarm-red-turns-run-red",
        "lane-hardcoded",
        "no-matrix",
    ],
)
def test_a_wrong_nightly_is_refused(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], object]
) -> None:
    result = _judge(_mutated(tmp_path, mutate))
    assert result.admitted is False
    assert result.exit_code == 1
    assert result.status == "failure"
    assert result.violations


def test_a_missing_workflow_is_refused(tmp_path: Path) -> None:
    assert _judge(tmp_path).exit_code == 1
