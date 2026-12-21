# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Action-time gate refusals return the exact provisional arm to polling."""

import json
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from omnimarket.events.pr_landing_github.enum_pr_landing_github_failure_reason import (
    EnumPrLandingGithubFailureReason as Reason,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation as Op,
)
from omnimarket.events.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import EnumPrLandingState
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubFailedIngress,
    ModelPrLandingReconcileCommand,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
    decode_row,
    encode_row,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers import HandlerPrLandingReducer
from tests.unit.nodes.node_pr_landing_orchestrator import (
    test_pr_landing_gate_facts_omn_20866 as gate,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    QUOTA,
    FixedGateFacts,
    answer,
    only_request,
    requests_in,
)

pytestmark = pytest.mark.unit


def _refusal(req: ModelPrLandingGithubRequest) -> ModelPrLandingGithubFailedIngress:
    assert req.head_sha is not None
    return ModelPrLandingGithubFailedIngress(
        correlation_id=req.correlation_id,
        repository=req.repository,
        pr_number=req.pr_number,
        operation=req.operation,
        mode=req.mode,
        head_sha=req.head_sha,
        reason=Reason.GATE_WITHHELD,
        detail="ledger_hold_in_force",
        pr_state=gate._pr_state(req.pr_number, req.head_sha),
        quota=QUOTA,
        http_status=200,
    )


@pytest.mark.parametrize("operation", [Op.ARM_AUTO_MERGE, Op.ENQUEUE])
async def test_gate_refusal_requires_fresh_poll(operation: Op) -> None:
    facts = FixedGateFacts(pass_every_head=True)
    store = InMemoryPrLandingRowStore()
    config = replace(
        load_contract_config(),
        queue_repos=frozenset({gate.CANARY} if operation is Op.ENQUEUE else set()),
    )
    handler = HandlerPrLandingOrchestrator(
        reducer=HandlerPrLandingReducer(),
        arm_gate=HandlerPrArmGate(),
        gate_facts=facts,
        store=store,
        config=config,
    )
    recorded = gate._recorded(3639)
    head = recorded["head_sha"]
    read = only_request(await handler.handle(gate._observed(3639, head)))
    snapshot = gate._pr_state(3639, head)
    checks = only_request(await handler.handle(answer(read, pr_state=snapshot)))
    arm = only_request(await handler.handle(gate._head_checks_answer(checks, recorded)))
    assert arm.operation is operation
    refusal = _refusal(arm)
    events = await handler.handle(refusal)
    assert requests_in(events) == []
    (moved,) = gate._transitions(events)
    assert moved.trigger == "gate_withheld"
    assert moved.from_state is EnumPrLandingState.READY
    assert moved.to_state is EnumPrLandingState.CHECKS_PENDING
    assert moved.withheld_reason == refusal.detail
    assert await handler.handle(refusal) == []
    row, _ = await store.load(refusal.landing_key)
    assert row is not None
    assert row.landing is not None
    assert row.effect_in_flight is None
    assert row.landing.armed is None
    assert row.head_checks_etag is None
    assert row.pr_state_etag is None
    # Polling while a hold still exists must not reissue the old arm.
    facts.holds = (gate._hold("omnimarket#3639", repo="omnimarket"),)
    poll = ModelPrLandingReconcileCommand(
        repository=arm.repository,
        pr_number=arm.pr_number,
        landing_key=refusal.landing_key,
        tick_id="still-held",
        requested_at=row.updated_at + timedelta(minutes=2),
    )
    fresh = only_request(await handler.handle(poll))
    assert fresh.operation is Op.READ_PR_STATE
    reread = only_request(await handler.handle(answer(fresh, pr_state=snapshot)))
    assert reread.operation is Op.READ_HEAD_CHECKS
    assert reread.etag is None
    pending = await handler.handle(gate._head_checks_answer(reread, recorded))
    assert requests_in(pending) == []
    (held,) = gate._transitions(pending)
    assert held.to_state is EnumPrLandingState.CHECKS_PENDING
    facts.holds = ()
    release = poll.model_copy(
        update={
            "tick_id": "release",
            "requested_at": poll.requested_at + timedelta(minutes=2),
        }
    )
    snapshot_read = only_request(await handler.handle(release))
    checks_read = only_request(
        await handler.handle(answer(snapshot_read, not_modified=True))
    )
    assert checks_read.operation is Op.READ_HEAD_CHECKS
    assert checks_read.etag is None
    next_arm = only_request(
        await handler.handle(gate._head_checks_answer(checks_read, recorded))
    )
    assert next_arm.operation is operation
    assert next_arm.correlation_id != arm.correlation_id
    assert len(facts.reads) == 3


@pytest.mark.parametrize("operation", [Op.ARM_AUTO_MERGE, Op.ENQUEUE])
@pytest.mark.parametrize("title", ["OMN-77", "no ticket", "OMN-20866 OMN-77"])
async def test_changed_ticket_stays_withheld_across_polls(
    title: str, operation: Op
) -> None:
    facts = FixedGateFacts(pass_every_head=True)
    store = InMemoryPrLandingRowStore()
    config = replace(
        load_contract_config(),
        queue_repos=frozenset({gate.CANARY} if operation is Op.ENQUEUE else set()),
    )
    handler = HandlerPrLandingOrchestrator(store=store, gate_facts=facts, config=config)
    recorded = gate._recorded(3639)
    observed = gate._observed(3639, recorded["head_sha"])
    initial = gate._pr_state(3639, recorded["head_sha"]).model_copy(
        update={"base_sha": "a" * 40}
    )
    read = only_request(await handler.handle(observed))
    checks = only_request(await handler.handle(answer(read, pr_state=initial)))
    old = only_request(await handler.handle(gate._head_checks_answer(checks, recorded)))
    assert old.operation is operation
    changed = initial.model_copy(update={"title": title})
    refusal = _refusal(old).model_copy(
        update={"detail": "mutation_not_authorized", "pr_state": changed}
    )
    await handler.handle(refusal)
    # A fresh 200 then a 304 after restart both see the same mismatch.
    restored = initial.model_copy(update={"title": "new wording OMN-20866"})
    for i, snapshot in enumerate((changed, None, restored, None), 1):
        handler = HandlerPrLandingOrchestrator(
            store=store, gate_facts=facts, config=config
        )
        tick = observed.model_copy(
            update={"observed_at": observed.observed_at + timedelta(minutes=2 * i)}
        )
        read = only_request(await handler.handle(tick))
        assert read.operation is Op.READ_PR_STATE
        checks = only_request(
            await handler.handle(
                answer(read, pr_state=snapshot, not_modified=snapshot is None)
            )
        )
        assert checks.operation is Op.READ_HEAD_CHECKS
        assert checks.etag is None
        # Restoring the original ticket cannot overrule a fresh ledger hold.
        facts.holds = (
            (gate._hold("omnimarket#3639", repo="omnimarket"),) if i == 3 else ()
        )
        events = await handler.handle(gate._head_checks_answer(checks, recorded))
        if i == 4:
            arm = only_request(events)
            assert arm.operation is operation
            assert arm.correlation_id != old.correlation_id
            continue
        assert requests_in(events) == []
        (held,) = gate._transitions(events)
        assert held.to_state is EnumPrLandingState.CHECKS_PENDING
        reason = "ledger_hold_in_force" if i == 3 else "mutation_not_authorized"
        assert held.withheld_reason
        assert held.withheld_reason.startswith(reason)
        row, _ = await store.load(refusal.landing_key)
        assert row
        assert row.landing
        assert row.landing.ticket_ids == ("OMN-20866",)
    assert len(facts.reads) == 3


@pytest.mark.parametrize("queue", [False, True])
@pytest.mark.parametrize("title", ["OMN-2 OMN-1", "reworded OMN-1 OMN-2", None])
async def test_queued_arm_cannot_follow_a_different_ticket(
    title: str | None, queue: bool
) -> None:
    config = replace(
        load_contract_config(), queue_repos=frozenset({gate.CANARY} if queue else set())
    )
    store = InMemoryPrLandingRowStore()
    handler = HandlerPrLandingOrchestrator(
        store=store,
        gate_facts=FixedGateFacts(pass_every_head=True),
        config=config,
    )
    recorded = gate._recorded(3639)
    observed = gate._observed(3639, recorded["head_sha"])
    initial = gate._pr_state(3639, recorded["head_sha"]).model_copy(
        update={"base_sha": "a" * 40, "title": "OMN-1 OMN-2"}
    )
    read = only_request(await handler.handle(observed))
    checks = only_request(await handler.handle(answer(read, pr_state=initial)))
    assert not requests_in(await handler.handle(observed))
    waiting = only_request(
        await handler.handle(gate._head_checks_answer(checks, recorded))
    )
    assert waiting.operation is Op.READ_PR_STATE
    if title is None:
        # A pre-upgrade conditional request can finish after the worker restarts.
        row, version = await store.load(observed.landing_key)
        assert row
        raw = json.loads(encode_row(row))
        raw.pop("observed_ticket_ids", None)
        assert await store.compare_and_set(
            observed.landing_key, version, decode_row(json.dumps(raw))
        )
        out = await handler.handle(answer(waiting, not_modified=True))
    else:
        fresh = initial.model_copy(update={"title": title})
        out = await handler.handle(answer(waiting, pr_state=fresh))
    if title and title.startswith("reworded"):
        assert only_request(out).operation is (
            Op.ENQUEUE if queue else Op.ARM_AUTO_MERGE
        )
    else:
        assert requests_in(out) == []
        (held,) = gate._transitions(out)
        assert held.trigger == "gate_withheld"
        assert held.to_state is EnumPrLandingState.CHECKS_PENDING


@pytest.mark.parametrize(
    "change",
    [
        {"operation": Op.ENQUEUE},
        {"head_sha": "8" * 40},
        {"pr_number": 3640},
        {"repository": "OmniNode-ai/omnibase_core"},
        {"correlation_id": UUID(int=1)},
        {"detail": "untrusted diagnostic text"},
    ],
)
async def test_unrelated_refusal_cannot_release_arm(change: dict[str, object]) -> None:
    handler, store, _, out = await gate._green_head_answer(
        FixedGateFacts(pass_every_head=True)
    )
    refusal = _refusal(only_request(out))
    before = await store.load(refusal.landing_key)
    assert await handler.handle(refusal.model_copy(update=change)) == []
    assert await store.load(refusal.landing_key) == before


@pytest.mark.parametrize("change", [{"head_sha": "8" * 40}, {"operation": Op.ENQUEUE}])
async def test_wrong_completion_cannot_confirm_an_in_flight_arm(
    change: dict[str, object],
) -> None:
    handler, store, _, out = await gate._green_head_answer(
        FixedGateFacts(pass_every_head=True)
    )
    arm = only_request(out)
    reply = answer(arm).model_copy(update=change)
    before = await store.load(reply.landing_key)
    assert await handler.handle(reply) == []
    assert await store.load(reply.landing_key) == before
    assert (
        gate._transitions(await handler.handle(_refusal(arm)))[0].trigger
        == "gate_withheld"
    )


async def test_uncertain_mutation_does_not_rearm() -> None:
    handler, store, _, out = await gate._green_head_answer(
        FixedGateFacts(pass_every_head=True)
    )
    failure = _refusal(only_request(out)).model_copy(
        update={
            "reason": Reason.TRANSPORT_ERROR,
            "quota": None,
            "http_status": None,
            "pr_state": None,
        }
    )
    assert await handler.handle(failure) == []
    row, _ = await store.load(failure.landing_key)
    assert row is not None
    assert row.landing is not None
    assert row.landing.state is EnumPrLandingState.READY
    assert row.landing.armed is not None
    poll = ModelPrLandingReconcileCommand(
        repository=failure.repository,
        pr_number=failure.pr_number,
        landing_key=failure.landing_key,
        tick_id="uncertain",
        requested_at=row.updated_at + timedelta(minutes=2),
    )
    read = only_request(await handler.handle(poll))
    assert read.operation is Op.READ_PR_STATE
    assert await handler.handle(answer(read, not_modified=True)) == []
