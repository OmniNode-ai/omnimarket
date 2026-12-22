# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC41: the live-events projection never stores what was asked or what was answered.

MEASURED CAUSE (read 2026-12-22). ``node_projection_live_events`` subscribes to the delegation command and
events (``delegation-request``, ``routing-decision``, ``inference-response``, ``delegation-completed``,
``delegate-skill``, ``delegate-skill-completed`` ...) and stores each one as ``payload=json.dumps(raw)``
(handler_projection_live_events.py ``ModelLiveEvent.from_raw``). That is the prompt, the system prompt and the
model's answer, verbatim, in ``live_events``, a table its own contract describes as platform-wide with no
tenant_id column. Every other place this text is kept is tenant-scoped (the per-tenant response-text projection),
and the egress scrub (omnibase_infra OMN-19439, MD-42) refuses to retain exactly these fields.

Failure modes, written before the change:
  P1 a delegation request's prompt reaches the stored payload.
  P2 a model's answer (inference response content, terminal content or response) reaches the stored payload.
  P3 text nested inside an attempt record or a list reaches the stored payload.
  P4 the summary line carries prompt text (task_description, prompt).
  P5 the scrub drops the operational facts the feed exists for (ids, topic, type, model, status, timings).
  P6 (review of omnimarket#8512) a text field outside the first list is stored: the packed context, the
     acceptance criteria, failure reasons, rule details, a repair prompt, validated output, the response contract.
  P7 a field named for prompt, answer or failure text that no list names yet is stored.
  P8 the name rule drops a count or a flag (prompt_tokens, has_prompt), which carry no text.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_projection_live_events.handlers.handler_projection_live_events import (
    ModelLiveEvent,
)

_SECRET_ASK = "Summarise the Q3 board minutes for ACME-PRIVATE-4471"
_SECRET_ANSWER = "The board approved the ACME-PRIVATE-4471 acquisition"
_SYSTEM = "You are ACME-PRIVATE-4471's assistant"


def _stored(raw: dict[str, Any], topic: str) -> ModelLiveEvent:
    return ModelLiveEvent.from_raw(raw, topic)


def _anywhere(event: ModelLiveEvent) -> str:
    return event.payload + "\n" + event.summary


@pytest.mark.unit
def test_a_delegation_request_prompt_is_not_stored() -> None:
    """P1, P5."""
    cid = str(uuid4())
    event = _stored(
        {
            "correlation_id": cid,
            "prompt": _SECRET_ASK,
            "task_type": "document",
            "emitted_at": "2026-12-22T15:41:02Z",
            "tenant_id": "91c74442-1233-4c97-b191-911a10346fdf",
        },
        "onex.cmd.omnibase-infra.delegation-request.v1",
    )
    assert "ACME-PRIVATE-4471" not in _anywhere(event)
    stored = json.loads(event.payload)
    assert stored["correlation_id"] == cid
    assert stored["task_type"] == "document"
    assert event.correlation_id == cid
    assert event.type == "COMMAND"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("topic", "raw"),
    [
        (
            "onex.evt.omnibase-infra.inference-response.v1",
            {"content": _SECRET_ANSWER, "model_used": "m", "latency_ms": 9},
        ),
        (
            "onex.evt.omnibase-infra.delegation-completed.v1",
            {"content": _SECRET_ANSWER, "model_used": "m", "quality_passed": True},
        ),
        (
            "onex.evt.omnimarket.delegate-skill-completed.v1",
            {
                "response": _SECRET_ANSWER,
                "prompt_text": _SECRET_ASK,
                "status": "completed",
            },
        ),
        (
            "onex.evt.omnibase-infra.routing-decision.v1",
            {"system_prompt": _SYSTEM, "selected_model": "m"},
        ),
        (
            "onex.evt.omnibase-infra.delegation-failed.v1",
            {"error_message": _SECRET_ANSWER, "status": "failed"},
        ),
    ],
)
def test_an_answer_or_system_prompt_is_not_stored(
    topic: str, raw: dict[str, object]
) -> None:
    """P2, P5."""
    event = _stored({"correlation_id": str(uuid4()), **raw}, topic)
    assert "ACME-PRIVATE-4471" not in _anywhere(event)
    stored = json.loads(event.payload)
    kept = {k: v for k, v in raw.items() if "ACME" not in str(v)}
    for key, value in kept.items():
        assert stored[key] == value, key


@pytest.mark.unit
def test_text_nested_in_attempts_and_lists_is_not_stored() -> None:
    """P3."""
    event = _stored(
        {
            "correlation_id": str(uuid4()),
            "attempts": [{"reasoning_preamble": _SECRET_ANSWER, "model": "m"}],
            "result": {
                "content": _SECRET_ANSWER,
                "tokens": 12,
                "messages": [{"role": "user", "content": _SECRET_ASK}],
            },
        },
        "onex.evt.omnimarket.delegate-skill-failed.v1",
    )
    assert "ACME-PRIVATE-4471" not in _anywhere(event)
    stored = json.loads(event.payload)
    assert stored["result"]["tokens"] == 12


@pytest.mark.unit
def test_the_summary_line_never_carries_the_ask() -> None:
    """P4: task_description and prompt are not summary sources; a status still is."""
    event = _stored(
        {
            "correlation_id": str(uuid4()),
            "task_description": _SECRET_ASK,
            "status": "requested",
        },
        "onex.cmd.omnimarket.delegate-skill.v1",
    )
    assert "ACME-PRIVATE-4471" not in _anywhere(event)
    assert event.summary == "requested"


@pytest.mark.unit
def test_a_platform_event_without_text_is_stored_unchanged() -> None:
    """P5 control: an event with no text-bearing field keeps its whole payload."""
    raw = {
        "node_id": "n1",
        "state": "ACTIVE",
        "message": "node became active",
        "emitted_at": "2026-12-22T15:41:02Z",
    }
    event = _stored(raw, "onex.evt.platform.node-state-change.v1")
    assert json.loads(event.payload) == raw
    assert event.summary == "node became active"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("topic", "raw"),
    [
        (
            "onex.cmd.omnibase-infra.delegation-request.v1",
            {
                "context_pack": _SECRET_ASK,
                "acceptance_criteria": [_SECRET_ASK],
                "task_type": "document",
            },
        ),
        (
            "onex.evt.omnibase-infra.delegation-failed.v1",
            {
                "failure_reason": _SECRET_ANSWER,
                "terminal_failure_reason": _SECRET_ANSWER,
                "contract_failure_reasons": [_SECRET_ANSWER],
                "escalation_history": [
                    {"failure_reasons": [_SECRET_ANSWER], "rung": 1}
                ],
                "status": "failed",
            },
        ),
        (
            "onex.evt.omnimarket.quality-gate-result.v1",
            {
                "rule_evaluations": [
                    {"rule": "length", "passed": False, "detail": _SECRET_ANSWER}
                ],
                "failure_reasons": [_SECRET_ANSWER],
                "passed": False,
            },
        ),
        (
            "onex.evt.omnimarket.delegate-skill-completed.v1",
            {
                "repair_prompt": _SECRET_ASK,
                "validated_output": {"answer_text": _SECRET_ANSWER},
                "abort_reason": _SECRET_ANSWER,
                "response_contract": _SECRET_ASK,
                "response_format": {"description": _SECRET_ASK},
                "response_contract_instruction": _SECRET_ASK,
                "status": "completed",
            },
        ),
    ],
)
def test_the_review_missed_text_fields_are_not_stored(
    topic: str, raw: dict[str, Any]
) -> None:
    """P6, P5: each named field is gone at any depth; the operational facts beside it stay."""
    event = _stored({"correlation_id": str(uuid4()), **raw}, topic)
    assert "ACME-PRIVATE-4471" not in _anywhere(event)
    stored = json.loads(event.payload)
    for key in ("task_type", "status", "passed"):
        if key in raw:
            assert stored[key] == raw[key], key
    if "escalation_history" in raw:
        assert stored["escalation_history"] == [{"rung": 1}]
    if "rule_evaluations" in raw:
        assert stored["rule_evaluations"] == [{"rule": "length", "passed": False}]


@pytest.mark.unit
def test_a_text_field_no_list_names_yet_is_not_stored() -> None:
    """P7: the name rule catches prompt, answer and failure text under new names."""
    event = _stored(
        {
            "correlation_id": str(uuid4()),
            "judge_prompt": _SECRET_ASK,
            "summary_text": _SECRET_ANSWER,
            "draft_content": _SECRET_ANSWER,
            "gate_failure_reason": _SECRET_ANSWER,
            "fix_instruction": _SECRET_ASK,
            "status": "completed",
        },
        "onex.evt.omnimarket.delegate-skill-completed.v1",
    )
    assert "ACME-PRIVATE-4471" not in _anywhere(event)
    assert json.loads(event.payload)["status"] == "completed"


@pytest.mark.unit
def test_counts_and_flags_under_text_like_names_are_kept() -> None:
    """P8: a number or a flag is never text, so the name rule keeps it."""
    raw = {
        "correlation_id": str(uuid4()),
        "prompt_tokens": 412,
        "completion_tokens": 88,
        "has_prompt": True,
        "prompt_chars": 1200.0,
    }
    event = _stored(raw, "onex.evt.omnibase-infra.inference-response.v1")
    assert json.loads(event.payload) == raw
