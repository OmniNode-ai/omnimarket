# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCodeJobClose alone (OMN-28279)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.model_code_job import EnumCodeFit
from omnimarket.models.model_code_job_event import (
    EnumCodeJobEnd,
    EnumCodeJobFinalTests,
    ModelCodeJobPlanned,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_code_job_close import (
    HandlerCodeJobClose,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_close import (
    ModelCodeJobClose,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    EnumCodeEditStatus,
    ModelCheckResult,
    ModelTurnReply,
)

pytestmark = pytest.mark.unit

AT = datetime(2026, 10, 1, tzinfo=UTC)


def planned() -> ModelCodeJobPlanned:
    return ModelCodeJobPlanned(
        correlation_id="corr-1",
        observed_at=AT,
        limit_used="unknown",
        fit=EnumCodeFit.FITS,
        number_of_parts=1,
    )


def request(**overrides: object) -> ModelCodeJobClose:
    fields: dict[str, object] = {
        "planned": planned(),
        "caller_lane": "lane-a",
        "ticket": "OMN-1",
        "status": EnumCodeEditStatus.ACCEPTED,
        "replies": (),
        "checks": (),
        "final_tests": None,
    }
    fields.update(overrides)
    return ModelCodeJobClose.model_validate(fields)


def check(status: str = "passed") -> ModelCheckResult:
    return ModelCheckResult(name="lint", status=status, duration_ms=10, exit_code=0)


def test_code_job_trace_handler_alone() -> None:
    result = HandlerCodeJobClose().handle(request())
    assert result.ended.end == EnumCodeJobEnd.PASSED
    assert result.ended.parent_tests == "not_run"
    assert result.ended.model_key == ""
    assert result.ended.cut_off_calls == 0
    assert result.traced.attempts == ()
    assert result.traced.checks == ()


def test_code_job_trace_with_no_reply() -> None:
    result = HandlerCodeJobClose().handle(request(replies=()))
    assert result.ended.model_key == ""
    assert result.ended.backend_id == ""
    assert result.traced.attempts == ()


def test_code_job_trace_with_a_cut_off_reply() -> None:
    first = ModelTurnReply(run_id="r0", ok=False, cut_off=True)
    reply = ModelTurnReply(run_id="r1", ok=False, cut_off=True).after(first)
    result = HandlerCodeJobClose().handle(
        request(status=EnumCodeEditStatus.CUT_OFF, replies=(reply,))
    )
    assert result.ended.end == EnumCodeJobEnd.CUT_OFF
    assert result.ended.cut_off_calls == 2
    assert result.traced.attempts[0].outcome == "cut_off"


def test_code_job_trace_with_an_invalid_reply() -> None:
    reply = ModelTurnReply(run_id="r1", ok=False, invalid_reason="boom")
    result = HandlerCodeJobClose().handle(request(replies=(reply,)))
    assert result.traced.attempts[0].outcome == "invalid"
    assert result.ended.end == EnumCodeJobEnd.PASSED


def test_code_job_trace_with_no_check() -> None:
    result = HandlerCodeJobClose().handle(request(checks=()))
    assert result.ended.parent_tests == "not_run"
    assert result.traced.checks == ()


def test_code_job_trace_with_a_red_check() -> None:
    result = HandlerCodeJobClose().handle(request(checks=(check("failed"),)))
    assert result.ended.parent_tests == "failed"
    assert result.traced.checks[0].status == "failed"


def test_code_job_trace_with_no_lane_and_ticket() -> None:
    result = HandlerCodeJobClose().handle(request(caller_lane=None, ticket=None))
    assert result.traced.caller_lane is None
    assert result.traced.ticket is None


def test_code_job_trace_both_events_share_observed_at_and_correlation_id() -> None:
    result = HandlerCodeJobClose().handle(
        request(final_tests=EnumCodeJobFinalTests.PASSED, checks=(check(),))
    )
    assert result.ended.observed_at == result.traced.observed_at == AT
    assert result.traced.emitted_at == AT
    assert result.ended.correlation_id == result.traced.correlation_id == "corr-1"
    assert result.ended.final_tests == EnumCodeJobFinalTests.PASSED
