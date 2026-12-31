# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Distinguish absent evidence from zero and attribute every fallback."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.events.pr_state import EnumPrState
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.rsd_delivery.model_evidence_identity import ChangeState
from omnimarket.models.rsd_delivery.model_evidence_reading import ReadingState
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    capture,
    capture_sources,
    checks,
    collect,
    identity,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_request import (
    ModelRsdDeliveryEvidenceRequest,
)

pytestmark = pytest.mark.unit
_REQ = ModelRsdDeliveryEvidenceRequest(
    repo="example/project", number=17, correlation_id=UUID(int=146)
)


def _project(ports: Mock, state: EnumPrState = EnumPrState.OPEN) -> None:
    at = datetime(2026, 12, 30, tzinfo=UTC)
    ports.project.side_effect = None
    ports.project.return_value = ModelPrStateRow(
        repo=_REQ.repo,
        pr_number=17,
        state=state,
        head_sha="a" * 40,
        base="dev",
        head_ref="feature",
        title="OMN-123",
        draft=False,
        author="writer",
        author_is_bot=False,
        labels=(),
        armed=False,
        queued=False,
        watcher_class="observer",
        required_verdict="GREEN",
        red_contexts=(),
        pending_contexts=(),
        ci_read_at=at.isoformat(),
        merged_at="",
        observed_at=at,
    )


def test_retains_both_gateway_heads_for_compute(evidence_ports: Mock) -> None:
    _project(evidence_ports)
    record = identity(collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id))
    assert record.head_source_one.value == record.head_source_two.value == "a" * 40
    assert record.head_after.value == "b" * 40


def test_each_failed_source_is_named_without_its_body(evidence_ports: Mock) -> None:
    gateway = evidence_ports.gateway.read
    calls = list(gateway.side_effect)
    calls[2] = TimeoutError("private failure text")
    gateway.side_effect = calls
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    build = Mock()
    result = capture(_REQ, reads, build)
    build.assert_not_called()
    assert result.refusal == "identity_unread"
    assert result.record is None
    assert "private failure text" not in result.model_dump_json()
    errors = {
        s.name: s.reading.error
        for s in result.sources
        if s.reading.state == ReadingState.not_read
    }
    assert errors == {"pr_state": "TimeoutError", "ci_checks": "TimeoutError"}


@pytest.mark.parametrize("state", [EnumPrState.CLOSED, EnumPrState.MERGED])
def test_projection_is_named_on_closed_changes(
    evidence_ports: Mock, state: EnumPrState
) -> None:
    _project(evidence_ports, state)
    gateway = evidence_ports.gateway.read
    calls = list(gateway.side_effect)
    merged = state == EnumPrState.MERGED
    calls[0] = calls[3] = calls[0].model_copy(
        update={
            "state": state.value.upper(),
            "merged": merged,
            "merge_commit_sha": "c" * 40 if merged else None,
        }
    )
    calls[1] = calls[1].model_copy(update={"prs": []})
    gateway.side_effect = calls
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    record = identity(reads)
    assert record.state == (
        ChangeState.merged if merged else ChangeState.closed_without_merge
    )
    assert record.draft is False
    assert {s.name: s.reading.value for s in capture_sources(reads)}[
        "draft_from_pr_state"
    ] == "false"


def test_rollup_explicitly_unread_forbids_assembly(evidence_ports: Mock) -> None:
    _project(evidence_ports)
    gateway = evidence_ports.gateway.read
    calls = list(gateway.side_effect)
    calls[2] = calls[2].model_copy(update={"overall": "unread"})
    gateway.side_effect = calls
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    build = Mock()
    result = capture(_REQ, reads, build)
    assert result.refusal == "rollup_unread"
    assert result.record is None
    build.assert_not_called()
    assert any(
        s.name == "ci_checks" and s.reading.error == "rollup_unread"
        for s in result.sources
    )


@pytest.mark.parametrize(
    ("count", "head_changed", "age", "complete"),
    [
        (0, False, 0, False),
        (1, False, 0, True),
        (1, True, 0, False),
        (1, False, 301, False),
    ],
)
def test_rollup_is_measured_even_when_incomplete(
    evidence_ports: Mock, count: int, head_changed: bool, age: int, complete: bool
) -> None:
    _project(evidence_ports)
    row = evidence_ports.project.return_value
    row_time = row.observed_at - timedelta(seconds=age)
    evidence_ports.project.return_value = row.model_copy(
        update={"ci_read_at": row_time.isoformat()}
    )
    gateway = evidence_ports.gateway.read
    calls = list(gateway.side_effect)
    if not head_changed:
        calls[3] = calls[0]
    calls[2] = calls[2].model_copy(update={"total": count, "passed": count})
    gateway.side_effect = calls
    reads = collect(evidence_ports, _REQ.repo, 17, _REQ.correlation_id)
    policy = ModelPrStateReadPolicy(
        projection_topic="fixture",
        max_row_age_seconds=300,
        wait_poll_seconds=1,
        terminal_verdicts=("GREEN",),
        terminal_states=(),
    )
    result = checks(reads, identity(reads), policy, ("Refuse a draft",))
    assert result.total == count
    assert result.read_whole is complete
    assert result.source.stale is (age > 300)
    assert result.source.state == ReadingState.read
