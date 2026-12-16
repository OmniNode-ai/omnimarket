# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The orphan-CLAIM judge for workflow lanes: auth-lapsed agents get their CLAIM terminalized and lane requeued."""

from __future__ import annotations

import pytest

from omnimarket.models.workflow_lane_orphan_claim.model_workflow_lane_orphan_claim import (
    ModelLaneRequeue,
    ModelWorkflowAgentRecord,
    ModelWorkflowLaneOrphanClaimRequest,
    ModelWorkflowLaneOrphanClaimResult,
)
from omnimarket.nodes.node_workflow_lane_orphan_claim_compute.handlers.handler_workflow_lane_orphan_claim import (
    HandlerWorkflowLaneOrphanClaim,
)

pytestmark = pytest.mark.unit

STAMP = "2026-12-14T19:00:00Z"


def _agent(
    *,
    label: str = "agent-1",
    state: str = "error",
    error: str = "authentication_failed",
    error_text: str = "Not logged in",
    lane: str = "lane-1",
    claim_time: str = "2026-12-14T18:30:00Z",
) -> ModelWorkflowAgentRecord:
    return ModelWorkflowAgentRecord(
        label=label,
        state=state,
        error=error,
        error_text=error_text,
        lane=lane,
        claim_time=claim_time,
    )


def _done_agent(
    *,
    label: str = "done-1",
    lane: str = "lane-done-1",
    claim_time: str = "2026-12-14T18:30:00Z",
) -> ModelWorkflowAgentRecord:
    return ModelWorkflowAgentRecord(
        label=label,
        state="done",
        error="",
        error_text="",
        lane=lane,
        claim_time=claim_time,
    )


def _claim_line(
    *,
    lane: str = "lane-1",
    claim_time: str = "2026-12-14T18:30:00Z",
) -> str:
    return f"{claim_time} | CLAIM | lane={lane}"


def _terminal_line(
    *,
    lane: str = "lane-1",
    claim_time: str = "2026-12-14T18:30:00Z",
) -> str:
    return f"{claim_time} | TERMINAL | lane={lane}"


def _make_request(
    *,
    agents: tuple[ModelWorkflowAgentRecord, ...] = (),
    ledger_lines: tuple[str, ...] = (),
    stamp: str = STAMP,
) -> ModelWorkflowLaneOrphanClaimRequest:
    return ModelWorkflowLaneOrphanClaimRequest(
        agents=agents,
        ledger_lines=ledger_lines,
        stamp=stamp,
    )


def _handle(
    request: ModelWorkflowLaneOrphanClaimRequest,
) -> ModelWorkflowLaneOrphanClaimResult:
    handler = HandlerWorkflowLaneOrphanClaim()
    return handler.handle(request)


def _expected_terminal_row(
    *,
    lane: str,
    claim_time: str,
    stamp: str = STAMP,
) -> str:
    return (
        f"{stamp} | TERMINAL | lane={lane} | outcome=failed | cause=auth-lapse "
        f"| closes-CLAIM={claim_time}"
    )


def _expected_requeue(lane: str, claim_time: str) -> ModelLaneRequeue:
    return ModelLaneRequeue(lane=lane, claim_time=claim_time)


# ── 1. six auth-failed agents with open CLAIMs → 6 terminal rows, 6 requeues ─


def test_six_auth_failed_agents_with_open_claims_terminalize() -> None:
    agents = tuple(
        _agent(
            label=f"agent-{i}",
            lane=f"lane-{i}",
            claim_time=f"2026-12-14T18:{30 + i}:00Z",
        )
        for i in range(1, 7)
    )
    ledger = tuple(
        _claim_line(
            lane=f"lane-{i}",
            claim_time=f"2026-12-14T18:{30 + i}:00Z",
        )
        for i in range(1, 7)
    )
    request = _make_request(agents=agents, ledger_lines=ledger)
    result = _handle(request)

    assert len(result.terminal_rows) == 6
    assert len(result.requeues) == 6

    for i in range(1, 7):
        lane = f"lane-{i}"
        ct = f"2026-12-14T18:{30 + i}:00Z"
        expected = _expected_terminal_row(lane=lane, claim_time=ct)
        assert any(r.startswith(expected) for r in result.terminal_rows)
        assert _expected_requeue(lane, ct) in result.requeues


# ── 2. mixed fixture: 6 error + 3 done → only the 6 error agents produce rows ─


def test_mixed_fixture_done_agents_produce_no_rows() -> None:
    error_agents = tuple(
        _agent(
            label=f"agent-{i}",
            lane=f"lane-{i}",
            claim_time=f"2026-12-14T18:{30 + i}:00Z",
        )
        for i in range(1, 7)
    )
    done_agents = tuple(
        _done_agent(
            label=f"done-{i}",
            lane=f"lane-done-{i}",
            claim_time=f"2026-12-14T18:{30 + i}:00Z",
        )
        for i in range(1, 4)
    )
    agents = error_agents + done_agents

    ledger = tuple(
        _claim_line(
            lane=f"lane-{i}",
            claim_time=f"2026-12-14T18:{30 + i}:00Z",
        )
        for i in range(1, 7)
    ) + tuple(
        _claim_line(
            lane=f"lane-done-{i}",
            claim_time=f"2026-12-14T18:{30 + i}:00Z",
        )
        for i in range(1, 4)
    )

    request = _make_request(agents=agents, ledger_lines=ledger)
    result = _handle(request)

    assert len(result.terminal_rows) == 6
    assert len(result.requeues) == 6

    done_lanes = {f"lane-done-{i}" for i in range(1, 4)}
    for row in result.terminal_rows:
        for dl in done_lanes:
            assert f"lane={dl}" not in row
    for rq in result.requeues:
        assert rq.lane not in done_lanes


# ── 3. non-auth error (rate_limit) → no rows ─────────────────────────────────


def test_rate_limit_error_produces_no_rows() -> None:
    agents = (
        _agent(
            label="agent-rl",
            error="rate_limit",
            error_text="Too many requests",
            lane="lane-rl",
            claim_time="2026-12-14T18:30:00Z",
        ),
    )
    ledger = (_claim_line(lane="lane-rl", claim_time="2026-12-14T18:30:00Z"),)
    request = _make_request(agents=agents, ledger_lines=ledger)
    result = _handle(request)

    assert result.terminal_rows == ()
    assert result.requeues == ()


# ── 4. closed claim (CLAIM followed by TERMINAL) → no rows ───────────────────


def test_closed_claim_produces_no_rows() -> None:
    agents = (
        _agent(
            label="agent-closed",
            lane="lane-closed",
            claim_time="2026-12-14T18:30:00Z",
        ),
    )
    ledger = (
        _claim_line(lane="lane-closed", claim_time="2026-12-14T18:30:00Z"),
        _terminal_line(lane="lane-closed", claim_time="2026-12-14T18:45:00Z"),
    )
    request = _make_request(agents=agents, ledger_lines=ledger)
    result = _handle(request)

    assert result.terminal_rows == ()
    assert result.requeues == ()


# ── 5. done agent with open claim → no rows ──────────────────────────────────


def test_done_agent_with_open_claim_produces_no_rows() -> None:
    agents = (
        _done_agent(
            label="done-open",
            lane="lane-done-open",
            claim_time="2026-12-14T18:30:00Z",
        ),
    )
    ledger = (_claim_line(lane="lane-done-open", claim_time="2026-12-14T18:30:00Z"),)
    request = _make_request(agents=agents, ledger_lines=ledger)
    result = _handle(request)

    assert result.terminal_rows == ()
    assert result.requeues == ()


# ── 6. fed-back rows close the claim → second pass yields nothing ────────────


def test_fed_back_rows_close_the_claim() -> None:
    agents = (
        _agent(
            label="agent-fb",
            lane="lane-fb",
            claim_time="2026-12-14T18:30:00Z",
        ),
    )
    ledger = (_claim_line(lane="lane-fb", claim_time="2026-12-14T18:30:00Z"),)
    request = _make_request(agents=agents, ledger_lines=ledger)
    result = _handle(request)

    assert len(result.terminal_rows) == 1
    assert len(result.requeues) == 1

    # Feed the produced terminal row back as a ledger line.
    extended_ledger = ledger + result.terminal_rows
    request2 = _make_request(agents=agents, ledger_lines=extended_ledger)
    result2 = _handle(request2)

    assert result2.terminal_rows == ()
    assert result2.requeues == ()


# ── 7. deterministic: two identical invocations produce identical results ────


def test_deterministic_output() -> None:
    agents = (
        _agent(label="agent-a", lane="lane-a", claim_time="2026-12-14T18:30:00Z"),
        _agent(label="agent-b", lane="lane-b", claim_time="2026-12-14T18:31:00Z"),
    )
    ledger = (
        _claim_line(lane="lane-a", claim_time="2026-12-14T18:30:00Z"),
        _claim_line(lane="lane-b", claim_time="2026-12-14T18:31:00Z"),
    )
    request = _make_request(agents=agents, ledger_lines=ledger)

    result1 = _handle(request)
    result2 = _handle(request)

    assert result1.terminal_rows == result2.terminal_rows
    assert result1.requeues == result2.requeues


# ── 8. empty agents and empty ledger → no rows ───────────────────────────────


def test_empty_agents_and_ledger_produce_no_rows() -> None:
    request = _make_request()
    result = _handle(request)

    assert result.terminal_rows == ()
    assert result.requeues == ()


# ── 9. auth-failed agent but no CLAIM in ledger → no rows ────────────────────


def test_auth_failed_without_claim_in_ledger_produces_no_rows() -> None:
    agents = (
        _agent(
            label="agent-no-claim",
            lane="lane-no-claim",
            claim_time="2026-12-14T18:30:00Z",
        ),
    )
    request = _make_request(agents=agents, ledger_lines=())
    result = _handle(request)

    assert result.terminal_rows == ()
    assert result.requeues == ()


# ── 10. multiple lanes, only some open → only open lanes terminalize ─────────


def test_partial_open_claims_only_terminalize_open_lanes() -> None:
    agents = (
        _agent(label="agent-open", lane="lane-open", claim_time="2026-12-14T18:30:00Z"),
        _agent(
            label="agent-closed",
            lane="lane-closed",
            claim_time="2026-12-14T18:35:00Z",
        ),
    )
    ledger = (
        _claim_line(lane="lane-open", claim_time="2026-12-14T18:30:00Z"),
        _claim_line(lane="lane-closed", claim_time="2026-12-14T18:35:00Z"),
        _terminal_line(lane="lane-closed", claim_time="2026-12-14T18:40:00Z"),
    )
    request = _make_request(agents=agents, ledger_lines=ledger)
    result = _handle(request)

    assert len(result.terminal_rows) == 1
    assert len(result.requeues) == 1
    assert "lane=lane-open" in result.terminal_rows[0]
    assert result.requeues[0].lane == "lane-open"


# ── the node entry point is the handler and judges the same request alike ─


def test_node_entry_point_judges_like_the_handler() -> None:
    from omnimarket.nodes.node_workflow_lane_orphan_claim_compute.node import (
        NodeWorkflowLaneOrphanClaimCompute,
    )

    request = _make_request(
        agents=(
            _agent(label="agent-1", lane="lane-1", claim_time="2026-12-14T18:31:00Z"),
        ),
        ledger_lines=(_claim_line(lane="lane-1", claim_time="2026-12-14T18:31:00Z"),),
    )
    node = NodeWorkflowLaneOrphanClaimCompute()
    assert isinstance(node, HandlerWorkflowLaneOrphanClaim)
    result = node.handle(request)
    assert result == _handle(request)
    assert len(result.terminal_rows) == 1
