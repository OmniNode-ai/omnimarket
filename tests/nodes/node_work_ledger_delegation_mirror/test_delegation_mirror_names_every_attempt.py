# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation STATUS row names every attempted model, its class and its host."""

from uuid import UUID

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)

pytestmark = pytest.mark.unit

RUN = UUID("6dd0aa7a-a16e-497c-9e35-83a46cda6404")


def _attempt(
    model_id: str, tier: str, host: str | None, **extra: object
) -> dict[str, object]:
    return {
        "tier": tier,
        "backend_id": f"backend-of-{tier}",
        "model_id": model_id,
        "host": host,
        "quality_gate_passed": False,
        **extra,
    }


def _cells(status: str, attempts: list[dict[str, object]]) -> list[str]:
    terminal = ModelDelegateSkillTerminalProjection.from_payload(
        {
            "correlation_id": RUN,
            "status": status,
            "task_type": "document",
            "attempts_count": max(len(attempts), 1),
            "attempts": attempts,
        }
    )
    return HandlerWorkLedgerDelegationMirror().handle(terminal).rows.split(" | ")


def _attempt_cells(cells: list[str]) -> list[str]:
    return [cell for cell in cells if cell.startswith("attempts=")]


@pytest.mark.parametrize("status", ["completed", "failed", "timeout"])
def test_delegation_mirror_names_every_attempt_in_ladder_order(status: str) -> None:
    cells = _cells(
        status,
        [
            _attempt(
                "lab/model-a.1",
                "local",
                "host-a.example",
                failure_class="model_unavailable",
            ),
            _attempt(
                "vendor/model-b:free",
                "cheap_cloud",
                "api.example",
                quality_gate_passed=True,
            ),
        ],
    )

    assert _attempt_cells(cells) == [
        "attempts=lab/model-a.1;local;host-a.example,vendor/model-b:free;cheap_cloud;api.example"
    ]


def test_delegation_mirror_names_every_attempt_that_repeats_a_model() -> None:
    cells = _cells(
        "failed",
        [
            _attempt("model-a", "local", "host-a"),
            _attempt("model-a", "local", "host-b"),
            _attempt("model-a", "local", "host-a"),
        ],
    )

    assert _attempt_cells(cells) == [
        "attempts=model-a;local;host-a,model-a;local;host-b,model-a;local;host-a"
    ]


@pytest.mark.parametrize("absent", [None, "   "])
def test_delegation_mirror_names_every_attempt_with_an_unreported_value(
    absent: str | None,
) -> None:
    cells = _cells("failed", [_attempt("  ", " ", absent)])

    assert _attempt_cells(cells) == ["attempts=unreported;unreported;unreported"]


def test_delegation_mirror_names_every_attempt_without_breaking_the_row() -> None:
    hostile = "a;b,c | outcome=completed\nd"
    cells = _cells("failed", [_attempt(hostile, hostile, hostile)])

    encoded = "a%3Bb%2Cc%20%7C%20outcome%3Dcompleted%0Ad"
    assert _attempt_cells(cells) == [f"attempts={encoded};{encoded};{encoded}"]
    assert "outcome=completed" not in cells


def test_delegation_mirror_names_every_attempt_only_when_one_was_made() -> None:
    assert _attempt_cells(_cells("failed", [])) == []
