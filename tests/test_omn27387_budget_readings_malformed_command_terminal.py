# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A publisher-malformed command terminal is skipped by the budget readings writer (OMN-27387).

OMN-27370 made the writer skip the runtime's boundary failure terminal, keyed on
the ``payload_type`` of the wire envelope under ``_envelope``. On the dev runtime
that skip never fired: ``delegate-skill-failed.v1`` still dead-lettered with
``task_type`` missing. The recorded event below (read off the dev lane's
``delegate-skill-failed.v1`` topic, 2026-12-11T10:09:30Z) shows why. Its wire
envelope has ``payload_type: null`` and its payload is the
``ModelMalformedCommandTerminal`` (``failure_class: publisher_malformed``), not
the boundary terminal. The deployed kernel seam also hands the handler no
``_envelope`` at all, only the payload and the injected ``_db``, ``_event_type``,
``_topic``, ``_envelope_id`` and ``_envelope_timestamp`` keys.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_projection_delegation_budget_readings.handlers.handler_delegation_budget_readings_writer import (
    DelegationBudgetReadingsProjectionWriter,
)
from omnimarket.projection.envelope import is_boundary_failure_terminal
from tests.test_omn21326_delegation_budget_readings_projection import T0
from tests.test_omn21326_delegation_budget_readings_writer import _Db, _writer

pytestmark = pytest.mark.unit

FAILED_TOPIC = "onex.evt.omnimarket.delegate-skill-failed.v1"

#: The payload of the recorded dev-lane event (offset 143136, partition 0).
RECORDED_PAYLOAD: dict[str, Any] = {
    "topic": "onex.evt.omnimarket.delegate-skill-failed.v1",
    "correlation_id": "a48cb077-3402-4151-aad4-fb8922f0fe28",
    "workflow_id": None,
    "status": "failed",
    "failure_class": "publisher_malformed",
    "failure_code": "ONEX_CORE_345_ENVELOPE_VALIDATION_FAILED",
    "retryable": False,
    "failure_reason": "prompt: String should have at least 1 character",
    "origin_topic": "onex.cmd.omnimarket.delegate-skill.v1",
}


def _kernel_seam_delivery(payload: dict[str, Any]) -> dict[str, Any]:
    """What the deployed handler receives: the payload plus the injected keys, no ``_envelope``."""
    return {
        **payload,
        "_event_type": "delegate-skill-failed",
        "_topic": FAILED_TOPIC,
        "_envelope_id": "864dbb42-9f91-54b7-9d4e-5e6d379dc077",
        "_envelope_timestamp": T0,
    }


def test_the_recorded_malformed_command_terminal_is_a_skippable_terminal() -> None:
    assert is_boundary_failure_terminal(_kernel_seam_delivery(RECORDED_PAYLOAD))


def test_the_recorded_malformed_command_terminal_is_skipped_not_dead_lettered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _Db()
    writer: DelegationBudgetReadingsProjectionWriter = _writer(db, monkeypatch)
    out = writer.handle(_kernel_seam_delivery(RECORDED_PAYLOAD))
    assert out == {"rows_upserted": 0, "row": None}
    assert db.calls == []


def test_a_failed_terminal_with_no_task_type_and_no_failure_code_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # OMN-27557: a failure_code with no task_type is now acknowledged too, so the
    # malformed control names neither a failure code nor a refusal class.
    payload = {
        k: v
        for k, v in RECORDED_PAYLOAD.items()
        if k not in {"failure_class", "origin_topic", "failure_code"}
    }
    with pytest.raises(ValueError, match="task_type"):
        _writer(_Db(), monkeypatch).handle(_kernel_seam_delivery(payload))


def test_a_delegation_terminal_that_names_a_task_type_is_never_skipped() -> None:
    payload = {**RECORDED_PAYLOAD, "task_type": "research"}
    assert not is_boundary_failure_terminal(_kernel_seam_delivery(payload))
