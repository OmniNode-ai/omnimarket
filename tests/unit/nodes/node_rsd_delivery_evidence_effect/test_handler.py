# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT


"""Run the effect from its container binding through its serialized reply."""

from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.events.pr_state import EnumPrState
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers import (
    HandlerRsdDeliveryEvidence,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_request import (
    ModelRsdDeliveryEvidenceRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_result import (
    ModelRsdDeliveryEvidenceResult,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolDeliveryPorts,
)

pytestmark = pytest.mark.unit
_REQUEST = ModelRsdDeliveryEvidenceRequest(
    repo="example/project", number=17, correlation_id=UUID(int=17)
)


@pytest.fixture
def handler(evidence_ports: Mock) -> HandlerRsdDeliveryEvidence:
    at = datetime(2026, 12, 30, tzinfo=UTC)
    evidence_ports.project.side_effect = None
    evidence_ports.project.return_value = ModelPrStateRow(
        repo=_REQUEST.repo,
        pr_number=17,
        state=EnumPrState.OPEN,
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
    gateway = evidence_ports.gateway.read
    calls = list(gateway.side_effect)
    calls[-1] = calls[0]
    gateway.side_effect = calls
    evidence_ports.pr_state_policy = ModelPrStateReadPolicy(
        projection_topic="fixture",
        max_row_age_seconds=300,
        wait_poll_seconds=1,
        terminal_verdicts=("GREEN",),
        terminal_states=(),
    )
    evidence_ports.draft_guard_steps = ("Refuse a draft",)
    container = Mock()
    container.get_service.return_value = evidence_ports
    effect = HandlerRsdDeliveryEvidence(container)
    container.get_service.assert_called_once_with(ProtocolDeliveryPorts)
    return effect


def test_collects_once_without_fabricating_repair_history(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock
) -> None:
    result = handler.handle(_REQUEST)
    assert (
        ModelRsdDeliveryEvidenceResult.model_validate_json(result.model_dump_json())
        == result
    )
    assert result.refusal is None
    assert result.correlation_id == _REQUEST.correlation_id
    assert result.record is not None
    assert result.record.checks.read_whole
    assert result.record.readings.proof.passed is True
    assert result.record.history.source.state.value == "not_read"
    assert result.record.history.source.error == "no_history_source"
    assert result.record.history.repairs is None
    assert result.record.history.previous_event_id is None
    assert result.record.history.previous_state is None
    assert result.record.after_merge.use_state.value == "not_read"
    assert result.record.people.writer_lane is None
    assert evidence_ports.ledger.handle.call_count == 2
    assert evidence_ports.gateway.read.call_count == 4
    evidence_ports.project.assert_called_once_with("example/project", 17)
    evidence_ports.tracker.handle.assert_called_once()
    evidence_ports.proof.read.assert_called_once_with(
        "example/project", 17, "dev", "a" * 40
    )


def test_ledger_failure_does_not_drop_working_sources(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock
) -> None:
    evidence_ports.ledger.handle.side_effect = TimeoutError("private detail")
    result = handler.handle(_REQUEST)
    assert result.record is not None
    assert result.record.readings.source.error == "TimeoutError"
    assert result.record.people.source.state.value == "not_read"
    assert result.record.readings.proof.passed is True
    assert "private detail" not in result.model_dump_json()


@pytest.mark.parametrize("guards", [None, (), (" ",), "step", ("step", "step")])
def test_unbound_contract_cannot_authorize_a_decision(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock, guards: object
) -> None:
    evidence_ports.draft_guard_steps = guards
    result = handler.handle(_REQUEST)
    assert result.record is None
    assert result.refusal == "policy_unread"


def test_failed_final_read_gives_no_record(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock
) -> None:
    gateway = evidence_ports.gateway.read
    calls = list(gateway.side_effect)
    calls[-1] = TimeoutError("sensitive")
    gateway.side_effect = calls
    result = handler.handle(_REQUEST)
    assert result.record is None
    assert result.refusal == "identity_unread"
    assert result.sources[-1].reading.error == "TimeoutError"


def test_evidence_of_a_change_takes_each_source_once_with_its_time(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock
) -> None:
    result = handler.handle(_REQUEST)
    names = [source.name for source in result.sources]
    assert len(names) == len(set(names))
    assert all(source.reading.read_at for source in result.sources)
    assert names[-1] == "merged_pr_after"
    evidence_ports.project.assert_called_once()
    evidence_ports.tracker.handle.assert_called_once()
    evidence_ports.proof.read.assert_called_once()


def test_evidence_of_a_change_keeps_a_head_that_moved_before_the_second_read(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock
) -> None:
    gateway = evidence_ports.gateway.read
    calls = list(gateway.side_effect)
    calls[-1] = calls[0].model_copy(update={"head_sha": "b" * 40})
    gateway.side_effect = calls
    result = handler.handle(_REQUEST)
    assert result.record is not None
    assert result.record.identity.head_source_two.value == "a" * 40
    assert result.record.identity.head_after.value == "b" * 40
    assert result.sources[-1].reading.value == "b" * 40


@pytest.mark.parametrize(
    ("port", "method", "source"),
    [
        ("proof", "read", "proof"),
        ("tracker", "handle", "ticket_read"),
        ("ledger", "handle", "rows_by_pr"),
    ],
)
def test_evidence_of_a_change_stores_a_failed_source_as_not_read(
    handler: HandlerRsdDeliveryEvidence,
    evidence_ports: Mock,
    port: str,
    method: str,
    source: str,
) -> None:
    getattr(getattr(evidence_ports, port), method).side_effect = TimeoutError("no")
    result = handler.handle(_REQUEST)
    (entry,) = [item for item in result.sources if item.name == source]
    assert entry.reading.state.value == "not_read"
    assert entry.reading.value is None
    assert entry.reading.error == "TimeoutError"
    assert entry.reading.read_at
