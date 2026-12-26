# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A terminal PR overtakes queued work on the public watcher route (OMN-20866).

The heads, observation times and merge time are from omnimarket#8429.
The pending checks, older prompt's redelivery and late reply are modeled.
"""

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.events.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.events.pr_state import EnumPrState
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import (
    EnumPrLandingIntentKind,
    EnumPrLandingState,
    ModelPrLandingClosed,
    ModelPrLandingMerged,
    ModelPrLandingTransitioned,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingObservedPrompt,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
)
from omnimarket.nodes.node_pr_landing_orchestrator.state_codec import StateIoCodec
from omnimarket.nodes.node_pr_landing_reducer.handlers import HandlerPrLandingReducer
from omnimarket.nodes.node_pr_landing_reducer.models import ModelPrLandingReduceInput
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.enum_head_check_verdict import (
    EnumHeadCheckVerdict,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    REPO,
    ArmingGate,
    FixedClassifier,
    GoalAdmittedHandler,
    answer,
    merged,
    only_request,
    passing_gate_facts,
    pr_fact,
    prompt,
    reconcile,
    requests_in,
)
from tests.unit.nodes.node_pr_landing_reducer._builders import observation, start_row
from tests.unit.nodes.node_pr_state_emit_effect.helpers import event, event_v2

pytestmark = pytest.mark.unit

OLDER = ModelPrLandingObservedPrompt(
    repo=REPO,
    pr_number=8429,
    state=EnumPrState.OPEN,
    head_sha="c8331a7f59a90763c8eb06da08390d7a77704c6d",
    observed_at=datetime(2026, 12, 21, 22, 53, 42, tzinfo=UTC),
)
CURRENT = ModelPrLandingObservedPrompt(
    repo=REPO,
    pr_number=8429,
    state=EnumPrState.OPEN,
    head_sha="31b8112cd9e60636be77d9b966957d69996a1c77",
    observed_at=datetime(2026, 12, 21, 23, 56, 48, tzinfo=UTC),
)
OPEN = pr_fact(head=CURRENT.head_sha).model_copy(
    update={"pr_number": CURRENT.pr_number}
)
CLOSED = OPEN.model_copy(update={"state": "closed"})
NEWER = CURRENT.model_copy(
    update={"observed_at": CURRENT.observed_at + timedelta(minutes=5)}
)
MERGE = merged(datetime(2026, 12, 22, 0, 38, 50, tzinfo=UTC)).model_copy(
    update={"pr_number": CURRENT.pr_number}
)


def _handler(
    store: InMemoryPrLandingRowStore,
    classifier: FixedClassifier,
    cls: type[HandlerPrLandingOrchestrator] = GoalAdmittedHandler,
) -> HandlerPrLandingOrchestrator:
    return cls(
        store=store,
        classifier=classifier,
        arm_gate=ArmingGate(),
        gate_facts=passing_gate_facts(CURRENT.head_sha),
    )


@pytest.mark.parametrize("checking", [False, True])
@pytest.mark.parametrize("source", ["autobind", "reconcile"])
async def test_older_prompt_queues_read_without_backdating_active_work(
    source: str, checking: bool
) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    read = only_request(await handler.handle(CURRENT))
    if checking:
        only_request(await handler.handle(answer(read, pr_state=OPEN)))
    active, version = await store.load(CURRENT.landing_key)
    assert active is not None
    assert active.effect_in_flight is not None
    older = (
        reconcile(OLDER.observed_at).model_copy(
            update={"pr_number": CURRENT.pr_number, "landing_key": CURRENT.landing_key}
        )
        if source == "reconcile"
        else prompt(OLDER.observed_at, pr_number=CURRENT.pr_number)
    )
    assert not (await handler.handle_async(older)).events
    # A push prompt queues one read. A reconcile inside the interval since the
    # last reading asks for none, so two ticks give one reading (OMN-28437).
    queued = (
        active.model_copy(update={"pending_read": True})
        if source == "autobind"
        else active
    )
    after = version + 1 if source == "autobind" else version
    assert await store.load(CURRENT.landing_key) == (queued, after)
    restarted = _handler(store, FixedClassifier())
    assert not (await restarted.handle_async(older)).events
    assert await store.load(CURRENT.landing_key) == (queued, after)


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("snapshot_first", [False, True])
async def test_merge_before_first_snapshot_retires_read_once(
    pending: bool, snapshot_first: bool
) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    read = only_request(await handler.handle(CURRENT))
    if pending:
        assert not await handler.handle(NEWER)
    snapshot = answer(read, pr_state=CLOSED.model_copy(update={"merged": True}))
    events = await handler.handle(snapshot if snapshot_first else MERGE)
    (terminal,) = [e for e in events if isinstance(e, ModelPrLandingMerged)]
    assert terminal.head_sha == (CURRENT.head_sha if snapshot_first else None)
    assert not requests_in(events)
    row, _ = await store.load(CURRENT.landing_key)
    assert row is not None
    assert row.landing is not None
    assert row.landing.state is EnumPrLandingState.MERGED
    assert row.terminal_episodes == (0,)
    assert row.effect_in_flight is None
    assert not row.pending_read

    cold = InMemoryPrLandingRowStore()
    codec = StateIoCodec()
    assert await cold.compare_and_set(
        CURRENT.landing_key, 0, codec.decode(codec.encode(row))
    )
    restored = _handler(cold, FixedClassifier())
    before = await cold.load(CURRENT.landing_key)
    assert not await restored.handle(answer(read, pr_state=OPEN))
    assert not await restored.handle(snapshot)
    assert not await restored.handle(MERGE)
    assert not await restored.handle(CURRENT)
    assert await cold.load(CURRENT.landing_key) == before


async def test_first_read_rejects_another_pr_without_consuming_the_request() -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    read = only_request(await handler.handle(CURRENT))
    before = await store.load(CURRENT.landing_key)
    fact = CLOSED.model_copy(update={"merged": True})
    other = fact.model_copy(update={"pr_number": CURRENT.pr_number + 1})
    assert not await handler.handle(answer(read, pr_state=other))
    assert await store.load(CURRENT.landing_key) == before

    events = await handler.handle(answer(read, pr_state=fact))
    (terminal,) = [e for e in events if isinstance(e, ModelPrLandingMerged)]
    assert terminal.pr_number == CURRENT.pr_number
    assert terminal.head_sha == CURRENT.head_sha


async def test_merge_before_any_prompt_creates_no_row() -> None:
    store = InMemoryPrLandingRowStore()
    assert not await _handler(store, FixedClassifier()).handle(MERGE)
    row, _ = await store.load(CURRENT.landing_key)
    assert row is None


async def test_merge_overtakes_checks_and_an_older_watcher_prompt() -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    read = only_request(await handler.handle(CURRENT))
    checks = only_request(await handler.handle(answer(read, pr_state=OPEN)))
    assert not (await handler.handle_async(OLDER)).events
    busy, _ = await store.load(CURRENT.landing_key)
    assert busy is not None
    assert busy.pending_read
    assert busy.effect_in_flight is not None
    assert busy.effect_in_flight.correlation_id == checks.correlation_id

    emitted = (await handler.handle_async(MERGE)).events
    assert sum(isinstance(e, ModelPrLandingMerged) for e in emitted) == 1
    terminal, _ = await store.load(CURRENT.landing_key)
    assert terminal is not None
    assert terminal.landing is not None
    assert terminal.landing.state is EnumPrLandingState.MERGED
    assert terminal.landing.head_sha == CURRENT.head_sha  # CI carries no head.

    cold = InMemoryPrLandingRowStore()
    codec = StateIoCodec()
    assert await cold.compare_and_set(
        CURRENT.landing_key, 0, codec.decode(codec.encode(terminal))
    )
    classifier = FixedClassifier()
    restarted = _handler(cold, classifier)
    before = await cold.load(CURRENT.landing_key)
    assert not (await restarted.handle_async(answer(checks))).events
    assert classifier.calls == 0
    assert not terminal.pending_read
    assert terminal.effect_in_flight is None
    assert not (await restarted.handle_async(OLDER)).events
    assert not (await restarted.handle_async(MERGE)).events
    push = prompt(at=OLDER.observed_at, pr_number=CURRENT.pr_number)
    assert not (await restarted.handle_async(push)).events
    assert await cold.load(CURRENT.landing_key) == before


@pytest.mark.parametrize("from_closed", [False, True])
async def test_merged_refresh_after_restart_reports_the_confirmed_head(
    from_closed: bool,
) -> None:
    """Model a delayed refresh that first sees #8429's new head after merge."""
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier(EnumHeadCheckVerdict.PENDING))
    read = only_request(await handler.handle(OLDER))
    earlier = OPEN.model_copy(update={"head_sha": OLDER.head_sha})
    checks = only_request(await handler.handle(answer(read, pr_state=earlier)))
    assert not await handler.handle(CURRENT)
    refresh = only_request(await handler.handle(answer(checks)))
    if from_closed:
        closed = earlier.model_copy(update={"state": "closed"})
        await handler.handle(answer(refresh, pr_state=closed))
        refresh = only_request(await handler.handle(CURRENT))
    assert refresh.operation is EnumPrLandingGithubOperation.READ_PR_STATE
    assert refresh.head_sha == OLDER.head_sha

    busy, _ = await store.load(CURRENT.landing_key)
    assert busy is not None
    codec = StateIoCodec()
    cold = InMemoryPrLandingRowStore()
    assert await cold.compare_and_set(
        CURRENT.landing_key, 0, codec.decode(codec.encode(busy))
    )
    restarted = _handler(cold, FixedClassifier())
    reply = answer(refresh, pr_state=CLOSED.model_copy(update={"merged": True}))
    transition, terminal = (await restarted.handle_async(reply)).events
    assert isinstance(transition, ModelPrLandingTransitioned)
    assert isinstance(terminal, ModelPrLandingMerged)
    row, _ = await cold.load(CURRENT.landing_key)
    assert row is not None
    assert row.landing is not None
    assert row.landing.state is EnumPrLandingState.MERGED
    assert row.landing.head_sha == CURRENT.head_sha
    assert transition.head_sha == terminal.head_sha == CURRENT.head_sha
    assert row.terminal_episodes == ((0, 1) if from_closed else (0,))
    assert terminal.episode == row.terminal_episodes[-1]
    assert not row.pending_read
    assert not row.landing.outbox
    assert row.effect_in_flight is None
    assert not await restarted.handle(reply)
    assert not await restarted.handle(MERGE)


@pytest.mark.parametrize("seq", [None, 1, 2, 3])
def test_only_a_newer_merge_snapshot_changes_an_armed_head(seq: int | None) -> None:
    row = start_row({"state": "ARMED", "head": "h1", "seq": 2, "armed": "auto_merge"})
    merged_pr = observation({"kind": "merged", "head": "h2", "seq": seq}, 0)
    result = HandlerPrLandingReducer().handle(
        ModelPrLandingReduceInput(state=row, observation=merged_pr)
    )
    assert result.state.state is EnumPrLandingState.MERGED
    assert result.state.head_sha == (merged_pr.head_sha if seq == 3 else row.head_sha)
    assert not result.intents
    assert not result.state.outbox


async def _queue_arm(
    store: InMemoryPrLandingRowStore, handler: HandlerPrLandingOrchestrator
) -> ModelPrLandingGithubRequest:
    read = only_request(await handler.handle(CURRENT))
    checks = only_request(await handler.handle(answer(read, pr_state=OPEN)))
    assert not await handler.handle(OLDER)
    refresh = only_request(await handler.handle(answer(checks)))
    queued, _ = await store.load(CURRENT.landing_key)
    assert queued is not None
    assert queued.landing is not None
    assert [i.kind for i in queued.landing.outbox] == [
        EnumPrLandingIntentKind.GITHUB_ARM
    ]
    return refresh


@pytest.mark.parametrize("is_merged", [True, False])
async def test_terminal_snapshot_discards_an_unsent_arm(is_merged: bool) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    refresh = await _queue_arm(store, handler)
    closed = CLOSED.model_copy(update={"merged": is_merged})
    events = await handler.handle(answer(refresh, pr_state=closed))
    expected = ModelPrLandingMerged if is_merged else ModelPrLandingClosed
    assert sum(isinstance(e, expected) for e in events) == 1
    assert not requests_in(events)
    row, _ = await store.load(CURRENT.landing_key)
    assert row is not None
    assert row.landing is not None
    assert not row.landing.outbox
    assert row.effect_in_flight is None
    if not is_merged:
        read = only_request(await handler.handle(NEWER))
        await handler.handle(answer(read, pr_state=OPEN))
        resumed, _ = await store.load(CURRENT.landing_key)
        assert resumed is not None
        assert resumed.landing is not None
        assert resumed.landing.episode == row.landing.episode + 1
        assert resumed.landing.state is EnumPrLandingState.CHECKS_PENDING


@pytest.mark.parametrize(
    ("is_merged", "already_pending"), [(True, False), (False, False), (False, True)]
)
async def test_new_open_prompt_during_a_read_survives_only_closed(
    is_merged: bool,
    already_pending: bool,
) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    refresh = await _queue_arm(store, handler)
    if already_pending:
        assert not await handler.handle(OLDER)
    assert not await handler.handle(NEWER)
    closed = CLOSED.model_copy(update={"merged": is_merged})
    events = await handler.handle(answer(refresh, pr_state=closed))
    if is_merged:
        assert not requests_in(events)
        return
    assert sum(isinstance(e, ModelPrLandingClosed) for e in events) == 1
    read = only_request(events)
    assert read.operation is EnumPrLandingGithubOperation.READ_PR_STATE
    assert not await handler.handle(answer(refresh, pr_state=closed))
    restarted = _handler(store, FixedClassifier())
    reply = answer(read, pr_state=OPEN)
    poll = only_request(await restarted.handle(reply))
    assert poll.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    assert not await restarted.handle(reply)
    row, _ = await store.load(CURRENT.landing_key)
    assert row is not None
    assert row.landing is not None
    assert row.landing.state is EnumPrLandingState.CHECKS_PENDING
    assert row.landing.episode == 1
    assert row.terminal_episodes == (0,)
    assert not row.landing.outbox
    assert row.effect_in_flight is not None
    assert row.effect_in_flight.sent_at == NEWER.observed_at
    assert row.effect_in_flight.correlation_id == poll.correlation_id


async def test_legacy_merged_first_touch_only_retires_work() -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    refresh = await _queue_arm(store, handler)
    assert not await handler.handle(NEWER)
    busy, _ = await store.load(CURRENT.landing_key)
    assert busy is not None
    assert busy.landing is not None
    await handler.handle(MERGE)
    clean, _ = await store.load(CURRENT.landing_key)
    assert clean is not None
    assert clean.landing is not None
    assert clean.landing.state is EnumPrLandingState.MERGED
    legacy = clean.model_copy(
        update={
            "landing": clean.landing.model_copy(update={"outbox": busy.landing.outbox}),
            "pending_read": busy.pending_read,
            "effect_in_flight": busy.effect_in_flight,
        }
    )
    cold = InMemoryPrLandingRowStore()
    assert await cold.compare_and_set(CURRENT.landing_key, 0, legacy)
    restarted = _handler(cold, FixedClassifier())
    assert not await restarted.handle(answer(refresh, pr_state=OPEN))
    assert await cold.load(CURRENT.landing_key) == (clean, 2)
    assert not await restarted.handle(MERGE)
    assert await cold.load(CURRENT.landing_key) == (clean, 2)


@pytest.mark.parametrize("reply", ["304", "closed", "open"])
async def test_legacy_closed_read_cannot_release_an_old_arm(reply: str) -> None:
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    refresh = await _queue_arm(store, handler)
    queued, _ = await store.load(CURRENT.landing_key)
    assert queued is not None
    assert queued.landing is not None
    await handler.handle(answer(refresh, pr_state=CLOSED))
    read = only_request(await handler.handle(NEWER))
    row, _ = await store.load(CURRENT.landing_key)
    assert row is not None
    assert row.landing is not None
    assert row.landing.state is EnumPrLandingState.CLOSED
    legacy = row.model_copy(
        update={
            "landing": row.landing.model_copy(update={"outbox": queued.landing.outbox})
        }
    )
    cold = InMemoryPrLandingRowStore()
    assert await cold.compare_and_set(CURRENT.landing_key, 0, legacy)
    restarted = _handler(cold, FixedClassifier())
    fact = {"304": None, "closed": CLOSED, "open": OPEN}[reply]
    events = await restarted.handle(
        answer(read, pr_state=fact, not_modified=reply == "304")
    )
    operations = [r.operation for r in requests_in(events)]
    expected = (
        [EnumPrLandingGithubOperation.READ_HEAD_CHECKS] if reply == "open" else []
    )
    assert operations == expected
    saved, _ = await cold.load(CURRENT.landing_key)
    assert saved is not None
    assert saved.landing is not None
    assert saved.reads_answered == row.reads_issued
    assert saved.terminal_episodes == row.terminal_episodes
    assert not saved.landing.outbox
    if reply == "open":
        assert saved.landing.episode == 1
        assert saved.landing.state is EnumPrLandingState.CHECKS_PENDING
    else:
        assert not any(
            isinstance(e, (ModelPrLandingClosed, ModelPrLandingMerged)) for e in events
        )
        assert saved.landing.state is EnumPrLandingState.CLOSED
        assert saved.effect_in_flight is None


@pytest.mark.parametrize("version", [1, 2])
async def test_watcher_redelivery_during_its_read_preserves_the_due_check(
    version: int,
) -> None:
    # Exercise both wire contracts without assigning a digest to redacted captures.
    make_event = event if version == 1 else event_v2
    wire = make_event(
        repo=CURRENT.repo, pr_number=CURRENT.pr_number, head_sha=CURRENT.head_sha
    ).model_dump(mode="json")
    observed = ModelPrLandingObservedPrompt.model_validate(wire)
    store = InMemoryPrLandingRowStore()
    read = only_request(await _handler(store, FixedClassifier()).handle(observed))
    active, _ = await store.load(observed.landing_key)
    assert active is not None
    cold = InMemoryPrLandingRowStore()
    codec = StateIoCodec()
    assert await cold.compare_and_set(
        observed.landing_key, 0, codec.decode(codec.encode(active))
    )
    # The stored row already holds the judgment; a redelivery judges nothing.
    restarted = _handler(cold, FixedClassifier(), cls=HandlerPrLandingOrchestrator)
    before = await cold.load(observed.landing_key)
    assert not (await restarted.handle_async(observed)).events
    assert await cold.load(observed.landing_key) == before
    checks = only_request(await restarted.handle(answer(read, pr_state=OPEN)))
    assert checks.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    assert checks.head_sha == CURRENT.head_sha


@pytest.mark.parametrize(
    "change", ["later", "labels", "missing", "invalid", "uncertain"]
)
async def test_watcher_redelivery_preserves_independent_refresh(change: str) -> None:
    wire = event().model_dump(mode="json")
    observed = ModelPrLandingObservedPrompt.model_validate(wire)
    store = InMemoryPrLandingRowStore()
    handler = _handler(store, FixedClassifier())
    only_request(await handler.handle(observed))
    if change == "later":
        wire["observed_at"] = "2026-09-28T10:05:00Z"
    elif change == "labels":
        wire = event(labels=("hold",)).model_dump(mode="json")
    elif change == "missing":
        del wire["digest"]
    elif change == "invalid":
        wire["labels"] = ["hold"]
    else:
        row, version = await store.load(observed.landing_key)
        assert row is not None
        assert row.effect_in_flight is not None
        flight = row.effect_in_flight.model_copy(update={"recovery_uncertain": True})
        assert await store.compare_and_set(
            observed.landing_key,
            version,
            row.model_copy(update={"effect_in_flight": flight}),
        )
    followup = ModelPrLandingObservedPrompt.model_validate(wire)
    assert not (await handler.handle_async(followup)).events
    queued, _ = await store.load(observed.landing_key)
    assert queued is not None
    assert queued.pending_read
    # Redelivery of the original must not cancel the new refresh.
    assert not (await handler.handle_async(observed)).events
    queued, _ = await store.load(observed.landing_key)
    assert queued is not None
    assert queued.pending_read
