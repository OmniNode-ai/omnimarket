# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Omnimarket PRs reach the landing orchestrator from bus events alone (OMN-20866).

The orchestrator's per-PR start was the autobind push prompt
(``onex.cmd.omnimarket.occ-autobind.v1``), which omnimarket stopped publishing
when its change-control callers were deleted at its cut-over, so no omnimarket
PR reached it. The PR watcher's ``onex.evt.omnimarket.pr-state-observed.v1``
still carries omnimarket PRs. These tests replay real records of that topic,
read from the dev-lane broker, through the route the contract declares for it,
and follow a green, mergeable canary PR to a merge: GitHub refuses to arm a PR
it already reports clean, so the GitHub landing effect merges it at its head.
"""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from omnimarket.github_landing.github_landing_requests import MERGE_AT_HEAD_MUTATION
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.pending_command import (
    is_command_pending,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubMode,
    EnumPrLandingGithubOperation,
    ModelGithubPrStateFact,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import (
    EnumPrLandingState,
    ModelPrLandingTransitioned,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubCompletedIngress,
    ModelPrLandingGithubFailedIngress,
    ModelPrLandingMergedIngress,
    ModelPrLandingObservedPrompt,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
    decode_row,
    encode_row,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers.handler_pr_landing_reducer import (
    HandlerPrLandingReducer,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.enum_head_check_verdict import (
    EnumHeadCheckVerdict,
)
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    FakeGithubLandingTransport,
    load_scenario,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    HEAD_1,
    HEAD_2,
    KEY,
    PR,
    REPO,
    FixedClassifier,
    FixedGateFacts,
    GoalAdmittedHandler,
    admit_goal,
    answer,
    check_run,
    landing_reader,
    later,
    only_request,
    passing_gate_facts,
    pr_fact,
    requests_in,
)

pytestmark = pytest.mark.unit

_TOPIC = "onex.evt.omnimarket.pr-state-observed.v1"
_ROOT = Path(__file__).resolve().parents[4]
_CONTRACT = _ROOT / "src/omnimarket/nodes/node_pr_landing_orchestrator/contract.yaml"
_RECORDS = _ROOT / "tests/fixtures/pr_landing/pr_state_observed_dev_lane.json"
_CLEAN = "arm_auto_merge_clean_merges"


def _records() -> dict[tuple[str, int], dict[str, Any]]:
    data = json.loads(_RECORDS.read_text("utf-8"))
    assert data["topic"] == _TOPIC
    return {
        (r["value"]["repo"], r["value"]["pr_number"]): r["value"]
        for r in data["records"]
    }


def _route_model() -> type[ModelPrLandingObservedPrompt]:
    """The event model the contract routes the watcher's topic to, as the runtime does."""
    contract = yaml.safe_load(_CONTRACT.read_text("utf-8"))
    assert _TOPIC in contract["event_bus"]["subscribe_topics"]
    (route,) = [
        h for h in contract["handler_routing"]["handlers"] if h.get("topic") == _TOPIC
    ]
    assert route["handler"]["name"] == "HandlerPrLandingOrchestrator"
    model = getattr(
        importlib.import_module(route["event_model"]["module"]),
        route["event_model"]["name"],
    )
    assert isinstance(model, type)
    assert issubclass(model, ModelPrLandingObservedPrompt)
    return model


def _handler(
    verdict: EnumHeadCheckVerdict, store: InMemoryPrLandingRowStore | None = None
) -> HandlerPrLandingOrchestrator:
    """The runtime's handler (contract config, real reducer and arm gate)."""
    return GoalAdmittedHandler(
        reducer=HandlerPrLandingReducer(),
        arm_gate=HandlerPrArmGate(),
        classifier=FixedClassifier(verdict),
        store=store if store is not None else InMemoryPrLandingRowStore(),
        # No hold in force and a PASS lab proof for every head (OMN-20866).
        gate_facts=passing_gate_facts(),
    )


def _states(emitted: list[BaseModel]) -> list[EnumPrLandingState]:
    return [e.to_state for e in emitted if isinstance(e, ModelPrLandingTransitioned)]


async def test_real_watcher_records_prompt_a_read_through_the_contract_route() -> None:
    """Each dev-lane record of a prompted repository starts one live PR read; others none."""
    model = _route_model()
    records = _records()
    handler = _handler(EnumHeadCheckVerdict.GREEN)
    for repo, pr in (
        ("omnimarket", 3538),
        ("omnimarket", 3593),
        ("omnibase_infra", 4801),
    ):
        value = records[(repo, pr)]
        read = only_request(await handler.handle(model.model_validate(value)))
        assert read.operation is EnumPrLandingGithubOperation.READ_PR_STATE
        assert read.mode is EnumPrLandingGithubMode.ENFORCE
        assert read.repository == f"OmniNode-ai/{repo}"
        assert read.pr_number == pr
    other = records[("omniclaude", 2637)]
    assert await handler.handle(model.model_validate(other)) == []


@pytest.mark.parametrize("proof_lost", [False, True])
async def test_a_green_mergeable_canary_pr_is_merged_not_left_unarmed(
    proof_lost: bool,
) -> None:
    """Watcher record, PR read, green head, enforce arm; the effect merges it."""
    model = _route_model()
    value = _records()[("omnimarket", 3538)]
    scenario = load_scenario(_CLEAN)
    assert scenario.command["head_sha"] == value["head_sha"]
    store = InMemoryPrLandingRowStore()
    handler = _handler(EnumHeadCheckVerdict.GREEN, store)

    read = only_request(await handler.handle(model.model_validate(value)))
    await admit_goal(
        handler,
        "OmniNode-ai/omnimarket",
        value["pr_number"],
        value["head_sha"],
        at=datetime.fromisoformat(value["observed_at"]),
    )
    pr_state = ModelGithubPrStateFact.model_validate(
        {
            "pr_node_id": scenario.command["pr_node_id"],
            "pr_number": value["pr_number"],
            "head_sha": value["head_sha"],
            "base_ref": "dev",
            "base_sha": "a" * 40,
            "draft": False,
            # The watcher fixture redacts the title. Use the same ticket as the policy read.
            "title": ModelGithubPrStateFact.from_policy_read(
                scenario.exchanges[0].response.body
            ).title,
            "labels": (),
            "state": "open",
            "merged": False,
            "auto_merge_armed": False,
            "mergeable_state": "clean",
        }
    )
    head_read = only_request(await handler.handle(answer(read, pr_state=pr_state)))
    assert head_read.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    emitted = await handler.handle(answer(head_read))
    assert _states(emitted) == [EnumPrLandingState.READY]
    arm = only_request(emitted)
    assert arm.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
    assert arm.mode is EnumPrLandingGithubMode.ENFORCE

    # The GitHub landing effect, on GitHub's answers for a clean, unarmed PR.
    transport = FakeGithubLandingTransport.for_scenario(_CLEAN)
    facts = FixedGateFacts() if proof_lost else passing_gate_facts(value["head_sha"])
    result = await HandlerPrLandingGithubEffect(
        transport,
        gate_facts_factory=lambda _: facts,
        command_pending=partial(is_command_pending, load=landing_reader(store)),
        clock=lambda: datetime.fromisoformat(value["observed_at"]).timestamp() + 60,
    ).handle(arm)
    assert facts.reads == [(arm.repository, arm.pr_number, value["head_sha"])]
    if proof_lost:
        assert len(transport.sent) == 1
        assert isinstance(result, ModelPrLandingGithubFailed)
        assert result.detail == "lab_pass_missing"
        failed = ModelPrLandingGithubFailedIngress.model_validate_json(
            result.model_dump_json()
        )
        assert _states(await handler.handle(failed)) == [
            EnumPrLandingState.CHECKS_PENDING
        ]
        assert await handler.handle(failed) == []
        return
    transport.assert_drained()
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    mutation = transport.sent[-1]
    assert mutation.body is not None
    assert mutation.body["query"] == MERGE_AT_HEAD_MUTATION
    variables = mutation.body["variables"]
    assert isinstance(variables, dict)
    assert variables["head"] == value["head_sha"]

    completed = ModelPrLandingGithubCompletedIngress.model_validate(result.model_dump())
    assert _states(await handler.handle(completed)) == [EnumPrLandingState.ARMED]
    merged = ModelPrLandingMergedIngress.model_validate(
        {
            "event_id": "merged-3538",
            "repo": "OmniNode-ai/omnimarket",
            "branch": "dev",
            "pr_number": value["pr_number"],
            "ticket": "OMN-20866",
            "merged_at": datetime(2026, 10, 10, 7, 30, tzinfo=UTC).isoformat(),
        }
    )
    assert _states(await handler.handle(merged)) == [EnumPrLandingState.MERGED]


@pytest.mark.parametrize(
    ("stranded", "unchanged_pr"), [(False, True), (True, True), (True, False)]
)
async def test_watcher_resumes_pending_poll_after_304_and_restart(
    stranded: bool, unchanged_pr: bool
) -> None:
    """Only a matching read restores one poll, still due on the original clock."""
    op = EnumPrLandingGithubOperation
    store = InMemoryPrLandingRowStore()
    handler = _handler(EnumHeadCheckVerdict.PENDING, store)
    watcher = _route_model().model_validate(
        {
            "repo": REPO,
            "pr_number": PR,
            "state": "open",
            "head_sha": HEAD_1,
            "observed_at": later(0),
        }
    )
    snapshot = pr_fact().model_copy(
        update={"mergeable_state": "clean", "base_sha": "a" * 40}
    )
    read = only_request(await handler.handle(watcher))
    checks = only_request(
        await handler.handle(answer(read, pr_state=snapshot, etag="state"))
    )
    await handler.handle(answer(checks, etag="waiting"))
    due = only_request(
        await handler.handle(watcher.model_copy(update={"observed_at": later(3)}))
    )
    poll = only_request(
        await handler.handle(answer(due, not_modified=True, etag="state"))
    )
    assert poll.operation is op.READ_HEAD_CHECKS
    assert poll.etag == "waiting"
    unchanged = answer(poll, not_modified=True, etag="waiting")
    assert not requests_in(await handler.handle(unchanged))
    row, _ = await store.load(KEY)
    assert row
    assert row.landing
    assert row.landing.state is EnumPrLandingState.CHECKS_PENDING
    assert len(row.landing.outbox) == 1
    if stranded:
        # A pre-repair row serialized after the 304 consumed the last poll.
        row = row.model_copy(
            update={"landing": row.landing.model_copy(update={"outbox": ()})}
        )

    cold = InMemoryPrLandingRowStore()
    assert await cold.compare_and_set(KEY, 0, decode_row(encode_row(row)))
    restarted = _handler(EnumHeadCheckVerdict.GREEN, cold)
    assert await restarted.handle(unchanged) == []
    assert await cold.load(KEY) == (row, 1)

    early = only_request(
        await restarted.handle(watcher.model_copy(update={"observed_at": later(4)}))
    )
    reply = answer(
        early, not_modified=unchanged_pr, pr_state=None if unchanged_pr else snapshot
    )
    assert not requests_in(await restarted.handle(reply))
    saved, _ = await cold.load(KEY)
    assert saved
    assert saved.landing
    assert len(saved.landing.outbox) == 1
    assert saved.head_checks_read_at == later(3)
    read = only_request(
        await restarted.handle(watcher.model_copy(update={"observed_at": later(5)}))
    )
    fresh = only_request(await restarted.handle(answer(read, not_modified=True)))
    assert fresh.operation is op.READ_HEAD_CHECKS
    assert fresh.etag == "waiting"
    assert fresh.correlation_id != poll.correlation_id
    before = await cold.load(KEY)
    assert await restarted.handle(unchanged) == []
    assert await cold.load(KEY) == before
    arm = only_request(await restarted.handle(answer(fresh, etag="green")))
    assert arm.operation is op.ARM_AUTO_MERGE


def _watch(head: str, minute: int) -> ModelPrLandingObservedPrompt:
    return _route_model().model_validate(
        {
            "repo": REPO,
            "pr_number": PR,
            "state": "open",
            "head_sha": head,
            "observed_at": later(minute),
        }
    )


@pytest.mark.parametrize("unchanged", [False, True])
async def test_poll_new_head_does_not_inherit_previous_check_read(
    unchanged: bool,
) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(EnumHeadCheckVerdict.PENDING, store)
    read = only_request(await handler.handle(_watch(HEAD_1, 0)))
    first = only_request(await handler.handle(answer(read, pr_state=pr_fact())))
    runs = (check_run("ci", 11, 101),)
    await handler.handle(answer(first, check_runs=runs, etag="A"))
    read = only_request(await handler.handle(_watch(HEAD_1, 3)))
    old = only_request(await handler.handle(answer(read, not_modified=True)))
    await handler.handle(
        answer(
            old, not_modified=unchanged, check_runs=() if unchanged else runs, etag="A"
        )
    )

    read = only_request(await handler.handle(_watch(HEAD_2, 4)))
    assert read.head_sha == HEAD_1  # Request still echoes A. The new snapshot says B.
    fresh = only_request(
        await handler.handle(answer(read, pr_state=pr_fact(head=HEAD_2), etag="pr-B"))
    )
    assert fresh.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    assert fresh.head_sha == HEAD_2
    assert fresh.etag is None
    row, _ = await store.load(KEY)
    assert row
    assert row.landing
    assert row.landing.outbox == ()
    assert row.check_runs == ()
    assert row.head_checks_read_at is None
    assert row.pr_state_etag == "pr-B"


@pytest.mark.parametrize("unchanged", [False, True])
@pytest.mark.parametrize("queued", ["A", "AB", "BAB", "B", "current"])
async def test_poll_recovery_on_same_head_after_restart(
    queued: str, unchanged: bool
) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(EnumHeadCheckVerdict.PENDING, store)
    snapshot = pr_fact(head=HEAD_2)
    read = only_request(await handler.handle(_watch(HEAD_2, 4)))
    checks = only_request(await handler.handle(answer(read, pr_state=snapshot)))
    await handler.handle(answer(checks, etag="B"))
    # A PR read may already be in flight when the upgraded worker takes over.
    pending = only_request(await handler.handle(_watch(HEAD_2, 5)))
    row, _ = await store.load(KEY)
    assert row
    assert row.landing
    raw = json.loads(encode_row(row))
    if queued != "current":
        # Older rows can hold only B's poll but A's later reply. Timing alone
        # cannot tell which head the cached checks describe.
        raw.pop("head_checks_head_sha", None)
        raw["head_checks_etag"] = "A"
        raw["check_runs"] = [{"check": "ci", "run_id": 11}]
        raw["head_checks_read_at"] = later(5 if queued == "B" else 3).isoformat()
        (poll,) = raw["landing"]["outbox"]
        raw["landing"]["outbox"] = [
            dict(poll, head_sha=HEAD_1 if h == "A" else HEAD_2) for h in queued
        ]
    cold = InMemoryPrLandingRowStore()
    assert await cold.compare_and_set(KEY, 0, decode_row(json.dumps(raw)))
    restarted = _handler(EnumHeadCheckVerdict.PENDING, cold)
    due = {"B": 7, "current": 6}.get(queued, 5)
    for tick in range(5, due + 1):
        request = (
            pending
            if tick == 5
            else only_request(await restarted.handle(_watch(HEAD_2, tick)))
        )
        result = await restarted.handle(
            answer(
                request,
                not_modified=unchanged,
                pr_state=None if unchanged else snapshot,
            )
        )
        if tick < due:
            assert not requests_in(result)
    fresh = only_request(result)
    assert fresh.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    assert fresh.head_sha == HEAD_2
    assert fresh.etag == ("B" if queued == "current" else None)
    saved, _ = await cold.load(KEY)
    assert saved
    assert saved.landing
    assert saved.landing.outbox == ()
    assert saved.check_runs == ()
    assert saved.landing.state_entry_generation == row.landing.state_entry_generation


@pytest.mark.parametrize("queued_head", [HEAD_1, HEAD_2], ids=["retired", "current"])
async def test_poll_recovery_consumes_retired_head_in_flight_once(
    queued_head: str,
) -> None:
    store = InMemoryPrLandingRowStore()
    first = _handler(EnumHeadCheckVerdict.PENDING, store)
    read = only_request(await first.handle(_watch(HEAD_2, 4)))
    request = only_request(
        await first.handle(answer(read, pr_state=pr_fact(head=HEAD_2)))
    )
    row, _ = await store.load(KEY)
    assert row
    raw = json.loads(encode_row(row))
    old = raw["effect_in_flight"]["intent"]
    raw["landing"]["outbox"] = [dict(old, head_sha=queued_head)]
    old["head_sha"] = HEAD_1
    cold = InMemoryPrLandingRowStore()
    assert await cold.compare_and_set(KEY, 0, decode_row(json.dumps(raw)))
    classifier = FixedClassifier(EnumHeadCheckVerdict.GREEN)
    restarted = GoalAdmittedHandler(
        store=cold, classifier=classifier, gate_facts=passing_gate_facts()
    )
    late = answer(request.model_copy(update={"head_sha": HEAD_1}), etag="A")
    emitted = await restarted.handle(late)
    assert classifier.calls == 0
    fresh = only_request(emitted)
    assert fresh.head_sha == HEAD_2
    assert fresh.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    assert fresh.etag is None
    before = await cold.load(KEY)
    assert await restarted.handle(late) == []
    assert await cold.load(KEY) == before


def _check_reply(
    request: ModelPrLandingGithubRequest, *, missing: bool
) -> ModelPrLandingGithubCompletedIngress:
    contexts = ("ci", "extra") if missing else ("ci",)
    return answer(
        request, check_runs=(check_run("ci", 11, 101),), etag="checks"
    ).model_copy(update={"required_contexts": contexts})


@pytest.mark.parametrize("change", ["ref", "tip", "mergeability", "same", "304"])
async def test_same_head_rechecks_target_when_due(change: str) -> None:
    """A head ETag covers neither base rules nor the PR's mergeability."""
    store = InMemoryPrLandingRowStore()
    facts = passing_gate_facts()
    handler = GoalAdmittedHandler(store=store, gate_facts=facts)
    snapshot = pr_fact().model_copy(
        update={"base_sha": "a" * 40, "mergeable_state": "clean"}
    )
    initial = (
        snapshot.model_copy(update={"mergeable_state": "blocked"})
        if change == "mergeability"
        else snapshot
    )
    read = only_request(await handler.handle(_watch(HEAD_1, 0)))
    checks = only_request(await handler.handle(answer(read, pr_state=initial)))
    await handler.handle(_check_reply(checks, missing=change != "mergeability"))
    target = snapshot.model_copy(
        update={"ref": {"base_ref": "main"}, "tip": {"base_sha": "b" * 40}}.get(
            change, {}
        )
    )
    early = only_request(await handler.handle(_watch(HEAD_1, 1)))
    reply = answer(
        early,
        not_modified=change == "304",
        pr_state=None if change == "304" else target,
        etag="target",
    )
    assert not requests_in(await handler.handle(reply))
    saved, _ = await store.load(KEY)
    assert saved
    assert saved.landing
    assert len(saved.landing.outbox) == 1
    assert saved.head_checks_read_at == later(0)
    assert [ref.run_id for ref in saved.check_runs] == [11]
    due = only_request(await handler.handle(_watch(HEAD_1, 2)))
    assert due.etag == "target"
    poll = only_request(await handler.handle(answer(due, not_modified=True)))
    assert poll.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    assert poll.base_ref == target.base_ref
    if change in ("same", "304"):
        assert poll.etag == "checks"
        return
    assert poll.etag is None
    pending = await handler.handle(_check_reply(poll, missing=True))
    assert not requests_in(pending)
    assert facts.reads == []
    read = only_request(await handler.handle(_watch(HEAD_1, 4)))
    fresh = only_request(await handler.handle(answer(read, not_modified=True)))
    arm = only_request(await handler.handle(_check_reply(fresh, missing=False)))
    assert arm.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
    assert len(facts.reads) == 1


@pytest.mark.parametrize("legacy", [False, True])
async def test_check_cache_follows_observed_ticket_changes(legacy: bool) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(EnumHeadCheckVerdict.PENDING, store)
    original = pr_fact()
    read = only_request(await handler.handle(_watch(HEAD_1, 0)))
    checks = only_request(
        await handler.handle(answer(read, pr_state=original, etag="pr"))
    )
    await handler.handle(answer(checks, etag="checks"))
    if legacy:
        row, _ = await store.load(KEY)
        assert row
        raw = json.loads(encode_row(row))
        raw.pop("observed_ticket_ids", None)
        store = InMemoryPrLandingRowStore()
        assert await store.compare_and_set(KEY, 0, decode_row(json.dumps(raw)))
        handler = _handler(EnumHeadCheckVerdict.PENDING, store)
    for minute, title, etag in (
        (2, "OMN-2", None),
        (4, "reworded OMN-2", "checks"),
        (6, original.title, None),
    ):
        read = only_request(await handler.handle(_watch(HEAD_1, minute)))
        assert read.etag == (None if legacy and minute == 2 else "pr")
        update = answer(read, pr_state=pr_fact(title=title), etag="pr")
        checks = only_request(await handler.handle(update))
        assert checks.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
        assert checks.etag == etag
        await handler.handle(answer(checks, etag="checks"))


async def test_same_head_unserved_base_stays_pending_until_retargeted() -> None:
    facts = passing_gate_facts()
    handler = GoalAdmittedHandler(gate_facts=facts)
    snapshot = pr_fact().model_copy(
        update={"base_sha": "a" * 40, "mergeable_state": "clean"}
    )
    read = only_request(await handler.handle(_watch(HEAD_1, 0)))
    first = only_request(await handler.handle(answer(read, pr_state=snapshot)))
    await handler.handle(_check_reply(first, missing=True))
    read = only_request(await handler.handle(_watch(HEAD_1, 2)))
    other = snapshot.model_copy(update={"base_ref": "unserved"})
    poll = only_request(await handler.handle(answer(read, pr_state=other)))
    assert poll.base_ref == "unserved"
    pending = await handler.handle(_check_reply(poll, missing=False))
    assert not requests_in(pending)
    assert _states(pending) == [EnumPrLandingState.CHECKS_PENDING]
    assert facts.reads == []
    read = only_request(await handler.handle(_watch(HEAD_1, 4)))
    fresh = only_request(await handler.handle(answer(read, pr_state=snapshot)))
    assert fresh.etag is None
    arm = only_request(await handler.handle(_check_reply(fresh, missing=False)))
    assert arm.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
    assert len(facts.reads) == 1


@pytest.mark.parametrize(
    ("initial_draft", "initial_title", "next_draft", "next_title"),
    [
        (True, "OMN-20866", False, "WIP OMN-20866"),
        (False, "WIP OMN-20866", True, "OMN-20866"),
        (False, "no ticket", True, "OMN-20866"),
        (False, "no ticket", False, "WIP OMN-20866"),
        (False, "WIP OMN-20866", False, "ticket removed"),
        (True, "OMN-20866", False, "ticket removed"),
    ],
)
async def test_coalesced_read_keeps_ineligible_head_parked(
    initial_draft: bool, initial_title: str, next_draft: bool, next_title: str
) -> None:
    """A single read can lift one restriction while introducing another."""
    store = InMemoryPrLandingRowStore()
    gate = passing_gate_facts()
    handler = GoalAdmittedHandler(store=store, gate_facts=gate)
    for minute, (draft, title) in enumerate(
        [
            (initial_draft, initial_title),
            (next_draft, next_title),
            (next_draft, next_title),
        ]
    ):
        read = only_request(await handler.handle(_watch(HEAD_1, minute)))
        fact = pr_fact(draft=draft, title=title)
        emitted = await handler.handle(answer(read, pr_state=fact))
        assert not requests_in(emitted)
        saved, _ = await store.load(KEY)
        assert saved
        assert saved.landing
        assert saved.landing.state is EnumPrLandingState.PARKED
    assert not gate.reads
    read = only_request(await handler.handle(_watch(HEAD_1, 3)))
    clean = pr_fact(title="OMN-20866")
    checks = only_request(await handler.handle(answer(read, pr_state=clean)))
    assert checks.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS


async def test_coalesced_read_lifting_both_restrictions_polls_once() -> None:
    handler = GoalAdmittedHandler(gate_facts=passing_gate_facts())
    first = only_request(await handler.handle(_watch(HEAD_1, 0)))
    parked = pr_fact(draft=True, title="WIP OMN-20866")
    assert not requests_in(await handler.handle(answer(first, pr_state=parked)))
    read = only_request(await handler.handle(_watch(HEAD_1, 1)))
    clean = pr_fact(title="OMN-20866")
    checks = only_request(await handler.handle(answer(read, pr_state=clean)))
    assert checks.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
