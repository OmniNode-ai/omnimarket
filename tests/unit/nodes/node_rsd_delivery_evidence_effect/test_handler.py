# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT


"""Run the effect from its container binding through its serialized reply."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from pydantic import ValidationError

from omnimarket.events.pr_state import EnumPrState
from omnimarket.models.model_github_gateway_io import ModelPrTextResult
from omnimarket.models.model_pr_changed_paths import ModelPrChangedPathsResult
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.rsd_delivery.model_next_step import (
    ModelRsdDeliveryObserveComputeRequest,
)
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers import (
    handler_delivery_ports_bind as runtime,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_delivery_ports_bind import (
    HandlerDeliveryPortsBind,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    HandlerRsdDeliveryEvidence,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelDeliveryBindRequest,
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


async def bind_delivery_evidence(
    container: ModelONEXContainer, **bindings: Any
) -> HandlerRsdDeliveryEvidence:
    request = ModelDeliveryBindRequest(container=container, **bindings)
    await HandlerDeliveryPortsBind().handle(request)
    return HandlerRsdDeliveryEvidence(container)


required_names_policy = HandlerDeliveryPortsBind.required_names_policy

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
    assert evidence_ports.gateway.read.call_count == 5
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
    assert result.record.readings.source.error == "TimeoutError:pr_page_1"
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
    assert entry.reading.error == (
        "TimeoutError:pr_page_1" if port == "ledger" else "TimeoutError"
    )
    assert entry.reading.read_at


def _supply_gate_inputs(ports: Mock) -> None:
    pr, number = _REQUEST.repo, _REQUEST.number
    head = "a" * 40
    replies = list(ports.gateway.read.side_effect)
    replies[-1:-1] = [
        ModelPrTextResult(
            repo=pr,
            pr_number=number,
            base_ref="dev",
            head_sha=head,
            head_ref="feature",
            head_repo=pr,
            is_cross_repository=False,
            author="writer",
            title="OMN-123",
            body=f"Lab: head={head} exit 0",
            body_truncated=False,
            state="OPEN",
            is_draft=False,
            merged=False,
            total_count=0,
            truncated=False,
        ),
        ModelPrChangedPathsResult(
            repo=pr,
            pr_number=number,
            base_ref="dev",
            head_sha=head,
            base_sha="b" * 40,
            total_count=1,
            paths=("src/main.py",),
        ),
    ]
    ports.gateway.read.side_effect = replies
    prior = ports.ledger.handle.side_effect

    def query(request: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        if not request.kinds:
            return ModelWorkLedgerQueryResult.model_validate(prior(request))
        assert "RELEASE" in request.kinds
        return ModelWorkLedgerQueryResult(
            query=request.query,
            correlation_id=request.correlation_id,
            window_since=request.since,
            window_until=request.until,
        )

    ports.ledger.handle.side_effect = query


@pytest.mark.parametrize("use_gate", [False, True])
@pytest.mark.asyncio
async def test_host_container_uses_raw_projection_page(
    use_gate: bool,
    handler: HandlerRsdDeliveryEvidence,
    evidence_ports: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = evidence_ports.project.return_value.model_dump(mode="json")
    row["repo"] = "project"
    if use_gate:
        _supply_gate_inputs(evidence_ports)
        names = evidence_ports.required_source.read_rows.return_value[0]
        # Older than the state page limit, exactly at the audit policy boundary.
        at = evidence_ports.now() - required_names_policy()
        evidence_ports.required_source.read_rows.return_value = (
            names.model_copy(update={"audited_at": at}),
        )

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/projection/fixture"
        return httpx.Response(
            200,
            json={
                "topic": "fixture",
                "latest_event_at": row["observed_at"],
                "rows": [row],
                "truncated": False,
            },
        )

    client = httpx.Client(
        base_url="https://example.invalid", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(runtime, "open_projection_client", lambda _url: client)
    bound = await bind_delivery_evidence(
        ModelONEXContainer(),
        bus=runtime.DeliveryBus(
            evidence_ports.gateway, evidence_ports.ledger, evidence_ports.tracker
        ),
        required_source=evidence_ports.required_source,
        red_facts=evidence_ports.red_facts,
        proof=None if use_gate else evidence_ports.proof,
        now=evidence_ports.now,
        ledger_window=evidence_ports.ledger_window,
        max_pages=evidence_ports.max_pages,
        draft_guard_steps=evidence_ports.draft_guard_steps,
        pr_state_policy=evidence_ports.pr_state_policy,
        projection_url="https://example.invalid",
        timeout_s=1,
    )
    answer = bound.handle(_REQUEST)
    assert client.is_closed
    assert answer.refusal is None
    assert answer.record is not None
    evidence_ports.project.assert_not_called()
    assert answer.record.readings.proof.passed is True
    assert answer.record.checks.read_whole
    if use_gate:
        evidence_ports.proof.read.assert_not_called()
        assert evidence_ports.gateway.read.call_count == 7
        assert evidence_ports.ledger.handle.call_count == 3


def test_observer_reads_json_evidence_without_python_coercions(
    handler: HandlerRsdDeliveryEvidence,
) -> None:
    result = handler.handle(_REQUEST)
    assert result.record is not None
    wire = result.record.model_dump(mode="json")
    request = {"evidence": wire, "request_id": "trial"}
    decoded = ModelRsdDeliveryObserveComputeRequest.model_validate(request)
    assert decoded.evidence == result.record
    assert (
        ModelRsdDeliveryObserveComputeRequest.model_validate_json(
            decoded.model_dump_json()
        )
        == decoded
    )
    for invalid in (True, "17", 17.0):
        with pytest.raises(ValidationError):
            ModelRsdDeliveryObserveComputeRequest.model_validate(
                {**request, "evidence": {**wire, "number": invalid}}
            )
    wire["checks"]["read_whole"] = 1
    with pytest.raises(ValidationError):
        ModelRsdDeliveryObserveComputeRequest.model_validate(request)


def test_optional_failure_does_not_change_required_rollup(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock
) -> None:
    calls = list(evidence_ports.gateway.read.side_effect)
    good = calls[2].check_runs[0]
    bad = good.model_copy(update={"id": 2, "name": "optional", "conclusion": "failure"})
    calls[2] = calls[2].model_copy(update={"check_runs": [bad, good]})
    evidence_ports.gateway.read.side_effect = calls
    row = evidence_ports.project.return_value
    evidence_ports.project.return_value = row.model_copy(
        update={"red_contexts": ("optional",)}
    )
    result = handler.handle(_REQUEST)
    assert result.record is not None
    assert result.record.checks.read_whole
    assert result.record.checks.passed == result.record.checks.total == 1
    assert result.record.checks.failed == 0
    evidence_ports.required_source.read_rows.assert_called_once_with()


def test_required_port_wrong_reply_is_named(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock
) -> None:
    evidence_ports.required_contexts = Mock()
    evidence_ports.required_contexts.handle.return_value = {"contexts": ["unit"]}
    result = handler.handle(_REQUEST)
    assert result.refusal == "rollup_unread"
    assert any(
        s.name == "required_contexts" and s.reading.error == "unexpected_port_reply"
        for s in result.sources
    )


@pytest.mark.parametrize("age", ["after_state_limit", "after_audit_limit"])
def test_required_name_expiry_is_independent(
    handler: HandlerRsdDeliveryEvidence, evidence_ports: Mock, age: str
) -> None:
    names = evidence_ports.required_source.read_rows.return_value[0]
    policy = required_names_policy()
    state = timedelta(seconds=evidence_ports.pr_state_policy.max_row_age_seconds)
    evidence_ports.required_names_max_age = policy
    elapsed = (state if age == "after_state_limit" else policy) + timedelta(seconds=1)
    evidence_ports.required_source.read_rows.return_value = (
        names.model_copy(update={"audited_at": evidence_ports.now() - elapsed}),
    )
    result = handler.handle(_REQUEST)
    (ci,) = [s.reading for s in result.sources if s.name == "ci_checks"]
    if age == "after_state_limit":
        assert ci.error is None
        assert ci.value == "green"
    else:
        assert ci.error == "required_list_stale"
        assert ci.value is None


@pytest.mark.parametrize("response", [True, False, 1, None])
def test_per_red_observation_never_changes_counts(
    handler: HandlerRsdDeliveryEvidence,
    evidence_ports: Mock,
    response: bool | int | None,
) -> None:
    calls = list(evidence_ports.gateway.read.side_effect)
    job = calls[2].check_runs[0]
    red = job.model_copy(
        update={"conclusion": "failure", "completed_at": job.started_at}
    )
    calls[2] = calls[2].model_copy(update={"check_runs": [red]})
    calls.insert(-1, TimeoutError())
    evidence_ports.gateway.read.side_effect = calls
    row = evidence_ports.project.return_value
    evidence_ports.project.return_value = row.model_copy(
        update={"red_contexts": ("unit",), "required_verdict": "RED"}
    )
    supplier = Mock()
    supplier.red_answered_by_later_pending.return_value = response
    evidence_ports.red_answer = supplier if response is not None else None
    result = handler.handle(_REQUEST)
    (source,) = [
        s.reading
        for s in result.sources
        if s.name == "red_answered_by_later_pending.unit"
    ]
    if response is not None:
        supplier.red_answered_by_later_pending.assert_called_once_with(
            job.started_at, ()
        )
    if type(response) is bool:
        assert source.value == str(response).lower()
        assert source.error is None
    else:
        assert source.value is None
        assert source.error
    assert result.record is not None
    assert result.record.checks.failed == 1
    assert result.record.checks.passed == 0
