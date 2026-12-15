# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Failed delegate-skill terminals reach the budget readings table, not the dead letter topic (OMN-27370)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    EnumDelegationTerminalFailureCause,
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_projection_delegation_budget_readings.handlers.handler_delegation_budget_readings_writer import (
    _UPSERT,
)
from omnimarket.projection.envelope import BOUNDARY_FAILURE_TERMINAL_PAYLOAD_TYPE
from tests.test_omn21326_delegation_budget_readings_projection import T0
from tests.test_omn21326_delegation_budget_readings_writer import _Db, _writer

pytestmark = pytest.mark.unit

FAILED_TOPIC = "onex.evt.omnimarket.delegate-skill-failed.v1"
REFUSED_ID = UUID("0c2b1f64-5a1e-4e0b-8f0e-3d6f1a9a7b10")


def _refused_before_dispatch() -> dict[str, Any]:
    terminal = ModelDelegateSkillFailed(
        status="failed",
        correlation_id=REFUSED_ID,
        task_type="research",
        terminal_failure_cause=EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH,
        attempts_count=0,
        error_message="refused before any rung was dispatched",
    )
    return {
        **terminal.model_dump(mode="json"),
        "_topic": FAILED_TOPIC,
        "_envelope_timestamp": T0.isoformat(),
    }


def _boundary_failure() -> dict[str, Any]:
    """What the runtime publishes on the failed topic for a command it refused."""
    return {
        "correlation_id": str(REFUSED_ID),
        "failure_code": "command_refused",
        "_topic": FAILED_TOPIC,
        "_envelope_timestamp": T0.isoformat(),
        "_envelope": {"payload_type": BOUNDARY_FAILURE_TERMINAL_PAYLOAD_TYPE},
    }


def test_a_refused_before_dispatch_terminal_projects_exactly_one_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _Db()
    out = _writer(db, monkeypatch).handle(_refused_before_dispatch())
    assert out["rows_upserted"] == 1
    assert [query for query, _ in db.calls].count(_UPSERT) == 1
    assert db.calls[-1][1][1] == "failed"


def test_a_boundary_failure_terminal_is_skipped_not_dead_lettered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _Db()
    out = _writer(db, monkeypatch).handle(_boundary_failure())
    assert out == {"rows_upserted": 0, "row": None}
    assert db.calls == []


def test_a_malformed_failed_terminal_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery = _boundary_failure()
    del delivery["_envelope"]
    # OMN-27557: a failure_code with no task_type is acknowledged too.
    del delivery["failure_code"]
    with pytest.raises(ValueError, match="task_type"):
        _writer(_Db(), monkeypatch).handle(delivery)
