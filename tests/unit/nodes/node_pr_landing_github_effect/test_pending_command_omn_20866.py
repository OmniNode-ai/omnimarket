# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cold redelivery cannot revive an arm already refused (OMN-20866)."""

import json
from dataclasses import replace
from functools import partial
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from omnibase_infra.runtime.providers.provider_postgres_pool import ProviderPostgresPool
from pydantic import SecretStr

from omnimarket.config.settings import Settings
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.pending_command import (
    is_command_pending,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubOperation,
    ModelGithubPrStateFact,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import EnumPrLandingState
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubFailedIngress,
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
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    FakeGithubLandingTransport,
    ModelFixtureScenario,
    load_scenario,
)
from tests.unit.nodes.node_pr_landing_github_effect.test_clean_pr_merges_omn_20866 import (
    _command,
)
from tests.unit.nodes.node_pr_landing_orchestrator import (
    test_pr_landing_gate_facts_omn_20866 as gate,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    FixedGateFacts,
    GoalAdmittedHandler,
    answer,
    at_t0,
    landing_reader,
    only_request,
)

pytestmark = pytest.mark.unit


def _policy_scenario(name: str) -> ModelFixtureScenario:
    """Exercise enqueue on a confirmed clean read. Preserve the missing-status arm control."""
    scenario = load_scenario(name)
    if name != "enqueue_200":
        return scenario
    data = scenario.model_dump(mode="json")
    pr = data["exchanges"][0]["response"]["body"]["data"]["repository"]["pullRequest"]
    pr["mergeStateStatus"] = "CLEAN"
    return ModelFixtureScenario.model_validate(data)


def _policy_read(name: str) -> ModelGithubPrStateFact:
    """Use the fixture's actual ticket on both reads unless the test retitles the PR."""
    body = _policy_scenario(name).exchanges[0].response.body
    return ModelGithubPrStateFact.from_policy_read(body)


async def _dispatch_arm(
    name: str,
    store: InMemoryPrLandingRowStore,
    *,
    base_sha: str | None = "a" * 40,
    title: str | None = None,
) -> tuple[HandlerPrLandingOrchestrator, ModelPrLandingGithubRequest]:
    target = _command(name)
    pr, head = target.pr_number, target.required_head_sha()
    config = replace(
        load_contract_config(),
        queue_repos=frozenset({target.repository} if name == "enqueue_200" else set()),
    )
    handler = GoalAdmittedHandler(
        reducer=HandlerPrLandingReducer(),
        arm_gate=HandlerPrArmGate(),
        gate_facts=FixedGateFacts(pass_every_head=True),
        store=store,
        config=config,
    )
    read = only_request(await handler.handle(gate._observed(pr, head)))
    state = gate._pr_state(pr, head).model_copy(
        update={
            "pr_node_id": target.pr_node_id,
            "base_sha": base_sha,
            "title": _policy_read(name).title if title is None else title,
        }
    )
    checks = only_request(await handler.handle(answer(read, pr_state=state)))
    emitted = await handler.handle(
        gate._head_checks_answer(checks, gate._recorded(3639))
    )
    command = only_request(emitted)
    assert command.operation is target.operation
    assert command.mode is target.mode
    return handler, command


@pytest.mark.parametrize(
    "name", ["arm_auto_merge_200", "arm_auto_merge_clean_merges", "enqueue_200"]
)
@pytest.mark.parametrize(
    ("frozen", "observed", "allowed"),
    [
        ("a" * 40, "a" * 40, True),
        ("a" * 40, "b" * 40, False),
        ("a" * 40, None, False),
        ("a" * 40, "a" * 39, False),
        (None, "a" * 40, False),
        (None, None, False),
    ],
)
async def test_dispatch_requires_same_known_base_commit(
    name: str, frozen: str | None, observed: str | None, allowed: bool
) -> None:
    """Keep repository, PR, head, target name, authority and green checks identical."""
    store = InMemoryPrLandingRowStore()
    _, command = await _dispatch_arm(name, store, base_sha=frozen)
    scenario = _policy_scenario(name).model_dump(mode="json")
    read, _ = scenario["exchanges"]
    pr = read["response"]["body"]["data"]["repository"]["pullRequest"]
    if observed is None:
        pr.pop("baseRefOid", None)
    else:
        pr["baseRefOid"] = observed
    fake = FakeGithubLandingTransport(ModelFixtureScenario.model_validate(scenario))
    result = await HandlerPrLandingGithubEffect(
        fake,
        gate_facts_factory=lambda _: FixedGateFacts(pass_every_head=True),
        command_pending=partial(is_command_pending, load=landing_reader(store)),
        clock=at_t0,
    ).handle(command)
    if allowed and name != "arm_auto_merge_200":
        assert isinstance(result, ModelPrLandingGithubCompleted)
        fake.assert_drained()
        return
    assert len(fake.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == "mutation_not_authorized"


@pytest.mark.parametrize(
    ("name", "method", "base", "allowed"),
    [
        ("arm_auto_merge_200", "SQUASH", "dev", False),
        ("arm_auto_merge_clean_merges", "SQUASH", "dev", True),
        ("enqueue_200", "SQUASH", "dev", True),
        ("arm_auto_merge_200", "MERGE", "dev", False),
        ("arm_auto_merge_200", "REBASE", "dev", False),
        ("arm_auto_merge_clean_merges", "MERGE", "dev", False),
        ("arm_auto_merge_clean_merges", "REBASE", "dev", False),
        ("arm_auto_merge_200", "SQUASH", "main", False),
        ("arm_auto_merge_clean_merges", "SQUASH", "main", False),
        ("enqueue_200", "SQUASH", "main", False),
    ],
)
async def test_dispatch_requires_authorized_method_and_base(
    name: str, method: str, base: str, allowed: bool
) -> None:
    store = InMemoryPrLandingRowStore()
    _, sent = await _dispatch_arm(name, store)
    assert sent.merge_method == "SQUASH"
    row, _ = await store.load(f"{sent.repository}#{sent.pr_number}")
    assert row is not None
    assert row.base_ref == "dev"
    assert base in load_contract_config().served_base_refs
    command = ModelPrLandingGithubRequest.model_validate(
        {**sent.model_dump(), "merge_method": method}
    )
    scenario = _policy_scenario(name).model_dump(mode="json")
    read, write = scenario["exchanges"]
    pr = read["response"]["body"]["data"]["repository"]["pullRequest"]
    pr["baseRefName"] = base
    # Permit the altered write at the fake transport so only the gate can stop it.
    if sent.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE:
        write["request"]["body"]["variables"]["method"] = method
    fake = FakeGithubLandingTransport(ModelFixtureScenario.model_validate(scenario))
    result = await HandlerPrLandingGithubEffect(
        fake,
        gate_facts_factory=lambda _: FixedGateFacts(pass_every_head=True),
        command_pending=partial(is_command_pending, load=landing_reader(store)),
        clock=at_t0,
    ).handle(command)
    if allowed:
        assert isinstance(result, ModelPrLandingGithubCompleted)
        fake.assert_drained()
        return
    assert len(fake.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.correlation_id == sent.correlation_id
    # A target other than the frozen one is named by the frozen base check first.
    assert result.detail == (
        "mutation_not_authorized" if base == "dev" else "frozen triple moved: base_ref"
    )


@pytest.mark.parametrize("queue", [False, True])
@pytest.mark.parametrize("restored", [False, True])
@pytest.mark.parametrize(
    "status",
    ["CLEAN", "BLOCKED", "DIRTY", "UNKNOWN", "UNSTABLE", "HAS_HOOKS", "BEHIND", None],
)
async def test_final_read_must_match_authorized_merge_state(
    queue: bool, restored: bool, status: str | None
) -> None:
    """A later policy read can revoke a clean decision without changing either commit."""
    name = "enqueue_200" if queue else "arm_auto_merge_clean_merges"
    store = InMemoryPrLandingRowStore()
    _, command = await _dispatch_arm(name, store)
    if restored:  # An older producer could persist a non-clean state on a READY row.
        key = f"{command.repository}#{command.pr_number}"
        row, version = await store.load(key)
        assert row is not None
        row = row.model_copy(
            update={"merge_state_status": status.lower() if status else None}
        )
        assert await store.compare_and_set(key, version, decode_row(encode_row(row)))
    scenario = _policy_scenario(name).model_dump(mode="json")
    policy = scenario["exchanges"][0]["response"]["body"]["data"]["repository"][
        "pullRequest"
    ]
    if status is None:
        policy.pop("mergeStateStatus", None)
    else:
        policy["mergeStateStatus"] = status
    fake = FakeGithubLandingTransport(ModelFixtureScenario.model_validate(scenario))
    result = await HandlerPrLandingGithubEffect(
        fake,
        gate_facts_factory=lambda _: FixedGateFacts(pass_every_head=True),
        command_pending=partial(is_command_pending, load=landing_reader(store)),
        clock=at_t0,
    ).handle(command)
    if status == "CLEAN":
        assert isinstance(result, ModelPrLandingGithubCompleted)
        fake.assert_drained()
        return
    assert len(fake.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.reason.value == "gate_withheld"
    assert result.detail == "mutation_not_authorized"


@pytest.mark.parametrize("name", ["arm_auto_merge_clean_merges", "enqueue_200"])
async def test_refused_command_cannot_revive_on_cold_redelivery(name: str) -> None:
    store = InMemoryPrLandingRowStore()
    caller, arm = await _dispatch_arm(name, store)
    raw = arm.model_dump_json()
    first = FakeGithubLandingTransport(_policy_scenario(name))
    refusal = await HandlerPrLandingGithubEffect(
        first,
        gate_facts_factory=lambda _: FixedGateFacts(unreadable="offline"),
        command_pending=partial(is_command_pending, load=landing_reader(store)),
        clock=at_t0,
    ).handle(arm)
    assert isinstance(refusal, ModelPrLandingGithubFailed)
    assert refusal.detail == "ledger_holds_unknown"
    assert len(first.sent) == 1
    failed = ModelPrLandingGithubFailedIngress.model_validate(refusal.model_dump())
    (moved,) = gate._transitions(await caller.handle(failed))
    assert moved.to_state is EnumPrLandingState.CHECKS_PENDING
    row, _ = await store.load(failed.landing_key)
    assert row is not None
    assert row.effect_in_flight is None

    # Only the serialized row and the old command cross the restart.
    cold = InMemoryPrLandingRowStore()
    assert await cold.compare_and_set(
        failed.landing_key, 0, decode_row(encode_row(row))
    )
    replay = FakeGithubLandingTransport(_policy_scenario(name))
    result = await HandlerPrLandingGithubEffect(
        replay,
        gate_facts_factory=lambda _: FixedGateFacts(pass_every_head=True),
        command_pending=partial(is_command_pending, load=landing_reader(cold)),
        clock=at_t0,
    ).handle(ModelPrLandingGithubRequest.model_validate_json(raw))
    assert len(replay.sent) == 1  # policy read, no arm, merge or enqueue
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.correlation_id == arm.correlation_id
    assert result.reason.value == "gate_withheld"
    assert result.detail == "mutation_not_authorized: dispatch_not_owned"


_UNREAD = "goal_unreadable: read_failed"
_REFUSAL = {
    "absent": "mutation_not_authorized: dispatch_not_owned",
    "superseded": "mutation_not_authorized: dispatch_not_owned",
    # A recovery that dropped the flight leaves nothing outstanding.
    "recovered": "mutation_not_authorized: dispatch_not_owned",
    "ambiguous": "mutation_not_authorized: send_uncertain",
    "malformed": _UNREAD,
    "unreadable": _UNREAD,
    "no_infra": _UNREAD,
}


@pytest.mark.parametrize(
    "name", ["arm_auto_merge_200", "arm_auto_merge_clean_merges", "enqueue_200"]
)
@pytest.mark.parametrize(
    "stored",
    [
        "current",
        "absent",
        "superseded",
        "recovered",
        "ambiguous",
        "malformed",
        "unreadable",
        "no_infra",
    ],
)
async def test_effect_requires_its_current_state_io_dispatch(
    name: str, stored: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the real adapter with explicit settings and an isolated pool."""
    store = InMemoryPrLandingRowStore()
    _, arm = await _dispatch_arm(name, store)
    key = f"{arm.repository}#{arm.pr_number}"
    row, version = await store.load(key)
    assert row is not None
    assert row.effect_in_flight is not None
    if stored == "superseded":
        later = row.effect_in_flight.model_copy(update={"correlation_id": uuid4()})
        row = row.model_copy(update={"effect_in_flight": later})
    payload = "private-malformed-row" if stored == "malformed" else encode_row(row)
    if stored in {"recovered", "ambiguous"}:
        reason = "stale_in_flight_recovery" if stored == "recovered" else "other"
        payload = json.dumps({**json.loads(payload), "failure_reason": reason})
    record = (
        None if stored == "absent" else {"payload_json": payload, "version": version}
    )
    connection = AsyncMock()
    connection.fetchrow.return_value = record
    if stored == "unreadable":
        connection.fetchrow.side_effect = RuntimeError("private-malformed-row")
    pool = MagicMock()
    pool.close = AsyncMock()
    pool.acquire.return_value.__aenter__.return_value = connection
    create = AsyncMock(return_value=pool)
    monkeypatch.setattr(ProviderPostgresPool, "create", create)
    settings = Settings.model_construct(
        omnibase_infra_db_url=SecretStr(
            "" if stored == "no_infra" else "postgresql://fixture.invalid/fixture"
        ),
        omnidash_analytics_db_url=SecretStr("postgresql://fixture.invalid/analytics"),
    )
    monkeypatch.setattr(handler_module, "get_settings", lambda: settings)
    transport = FakeGithubLandingTransport(_policy_scenario(name))
    result = await HandlerPrLandingGithubEffect(
        transport,
        gate_facts_factory=lambda _: FixedGateFacts(pass_every_head=True),
        clock=at_t0,
    ).handle(arm)
    if stored == "no_infra":
        create.assert_not_awaited()
    else:
        # A command that reaches the write is read twice (OMN-20866).
        reads = 2 if stored == "current" and name != "arm_auto_merge_200" else 1
        assert connection.fetchrow.await_count == reads
        query, key_bound = connection.fetchrow.await_args.args
        assert "FROM pr_landing_workflow_state WHERE landing_key = $1" in query
        assert key_bound == key
        assert pool.close.await_count == reads
    if stored == "current" and name != "arm_auto_merge_200":
        assert isinstance(result, ModelPrLandingGithubCompleted)
        transport.assert_drained()
        return
    assert len(transport.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == _REFUSAL.get(stored, "mutation_not_authorized")
    assert "private-malformed-row" not in result.model_dump_json()


@pytest.mark.parametrize(
    "change",
    [
        {"repository": "other/omnimarket"},
        {"pr_number": 1},
        {"head_sha": "f" * 40},
        {"operation": EnumPrLandingGithubOperation.ENQUEUE},
        {"pr_node_id": "another-pr"},
    ],
)
async def test_same_correlation_is_insufficient(change: dict[str, object]) -> None:
    store = InMemoryPrLandingRowStore()
    _, arm = await _dispatch_arm("arm_auto_merge_clean_merges", store)
    key = f"{arm.repository}#{arm.pr_number}"
    # Force the same serialized row even if the lookup key changed.
    load = AsyncMock(return_value=await landing_reader(store)(key))
    policy = _policy_read("arm_auto_merge_clean_merges")
    assert await is_command_pending(arm, policy, load=load)
    assert not await is_command_pending(
        arm.model_copy(update=change), policy, load=load
    )


@pytest.mark.parametrize("name", ["arm_auto_merge_clean_merges", "enqueue_200"])
@pytest.mark.parametrize("reason", ["unrelated_failure", None, "", False])
async def test_ambiguous_recovery_survives_a_reconciliation(
    name: str, reason: object
) -> None:
    store = InMemoryPrLandingRowStore()
    handler, arm = await _dispatch_arm(name, store)
    key = f"{arm.repository}#{arm.pr_number}"
    raw, version = store._rows[key]
    payload = json.loads(raw)
    payload["failure_reason"] = reason
    store._rows[key] = json.dumps(payload), version
    await handler.handle(gate._observed(arm.pr_number, arm.required_head_sha()))
    row, current = await store.load(key)
    assert current > version
    assert row is not None
    assert row.effect_in_flight is not None
    assert row.effect_in_flight.correlation_id == arm.correlation_id
    assert "unrelated_failure" not in encode_row(row)
    policy = _policy_read(name)
    assert not await is_command_pending(arm, policy, load=landing_reader(store))


async def test_ownership_read_cannot_extend_ledger_freshness() -> None:
    store = InMemoryPrLandingRowStore()
    name = "arm_auto_merge_clean_merges"
    _, arm = await _dispatch_arm(name, store)
    gate_config = load_contract_config().gate_facts
    assert gate_config is not None
    clock = [2_000_000_000.0]

    async def delayed(
        command: ModelPrLandingGithubRequest, policy_read: ModelGithubPrStateFact
    ) -> bool:
        clock[0] += gate_config.ledger_freshness_bound.total_seconds() + 1
        return await is_command_pending(
            command, policy_read, load=landing_reader(store)
        )

    fake = FakeGithubLandingTransport(_policy_scenario(name))
    result = await HandlerPrLandingGithubEffect(
        fake,
        command_pending=delayed,
        clock=lambda: clock[0],
        gate_facts_factory=lambda _: FixedGateFacts(pass_every_head=True),
    ).handle(arm)
    assert len(fake.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == "ledger_holds_unknown"


@pytest.mark.parametrize("name", ["arm_auto_merge_clean_merges", "enqueue_200"])
@pytest.mark.parametrize(
    ("before", "after", "allowed"),
    [
        ("OMN-20866", "OMN-20866 updated title", True),
        ("OMN-20866", "feat(OMN-20866): closes OMN-20866", True),
        ("OMN-20866", "updated title", False),
        ("", "updated title", False),
        ("OMN-20866", "OMN-99999 updated title", False),
        ("OMN-20866", "OMN-20866 OMN-99999", False),
        ("OMN-20866 OMN-99999", "OMN-20866", False),
        ("OMN-20866 OMN-99999", "OMN-99999 OMN-20866", False),
        ("OMN-20866 OMN-99999", "feat(OMN-20866): closes OMN-99999", True),
    ],
)
async def test_dispatch_requires_live_ticket_token(
    name: str, before: str, after: str, allowed: bool
) -> None:
    """A title edit must preserve the green decision's nonempty, ordered ticket IDs."""
    store = InMemoryPrLandingRowStore()
    _, command = await _dispatch_arm(name, store, title=before or None)
    if not before:  # Even a restored READY row cannot authorize two empty ticket lists.
        key = f"{command.repository}#{command.pr_number}"
        row, version = await store.load(key)
        assert row is not None
        assert row.landing is not None
        landing = row.landing.model_copy(update={"ticket_ids": ()})
        assert await store.compare_and_set(
            key, version, row.model_copy(update={"landing": landing})
        )
    scenario = _policy_scenario(name).model_dump(mode="json")
    read, _ = scenario["exchanges"]
    pr = read["response"]["body"]["data"]["repository"]["pullRequest"]
    pr["title"] = after
    fake = FakeGithubLandingTransport(ModelFixtureScenario.model_validate(scenario))
    result = await HandlerPrLandingGithubEffect(
        fake,
        gate_facts_factory=lambda _: FixedGateFacts(pass_every_head=True),
        command_pending=partial(is_command_pending, load=landing_reader(store)),
        clock=at_t0,
    ).handle(command)
    if allowed:
        assert isinstance(result, ModelPrLandingGithubCompleted)
        fake.assert_drained()
    else:
        assert isinstance(result, ModelPrLandingGithubFailed)
        assert result.detail == "mutation_not_authorized"
        assert len(fake.sent) == 1
