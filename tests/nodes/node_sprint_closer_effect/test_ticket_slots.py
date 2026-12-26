# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closer run reads tickets in places: a place takes the next ticket as soon as it is free. A read cut by an ended
worker starts again, a read past its own limit is not read again, and a run recorded in batches still replays.

Right answers, worked out by hand, for four places unless said otherwise:

========================================  =====================================================================
case                                      answer
========================================  =====================================================================
nine tickets, the first very slow         2..9 are all read while 1 runs; at most 4 at once; outcomes in list
                                          order; nothing unreached
nine quick tickets                        each read once; at most 4 at once; nothing unreached
run time ends while three reads run       1..4 read, the three running ones finish; 5..9 unreached
two of the running reads cut              each of the two is read twice; every outcome is whole
one read slower than its limit            read once; named with that cause; counted as errored, not checked
one read fails with an ordinary error     read twice (two attempts); its place takes further tickets
two tickets                               at most 2 at once
empty list                                no outcomes, nothing unreached, run verdict nothing_listed
========================================  =====================================================================
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import JsonValue
from temporalio import activity
from temporalio.client import WorkflowFailureError, WorkflowHistory
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
    CloserRunVerdict,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_closeout
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
    LIMITS_SETTING_ID,
    read_ticket_read_limits,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearIssue,
    LiveSprintCloserSources,
    TicketReadOrder,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    TICKET_ACTIVITY,
    WORKFLOW_NAME,
    SprintCloserActivities,
    SprintCloserWorkflow,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCheckStatus,
    ModelCheckResult,
    ModelSprintCloserLimits,
    ModelSprintCloserPlan,
    ModelSprintCloserRunResult,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import stored_limits
from tests.nodes.node_sprint_closer_effect.test_exclusions_from_host_copy_omn28320 import (
    _host_root,
    _write_keep_list,
    _write_record,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

QUEUE = "sprint-closer-slot-test"
HISTORY = Path(__file__).parent / "fixtures" / "sprint_closer_history_in_batches.json"
SLOTS_MARKER = "sprint-closer-ticket-slots"
PASS = (
    ModelCheckResult(evidence_id="c1", status=EnumCheckStatus.PASS, binds=("AC1",)),
)


def _ids(count: int) -> list[str]:
    return [f"OMN-{n}" for n in range(1, count + 1)]


class FakeLinear:
    def __init__(self, ids: list[str]) -> None:
        self.ids = ids

    def open_issue_ids(self, project_id: str) -> list[str]:
        return list(self.ids)

    def read_issue(self, ticket_id: str) -> LinearIssue:
        return LinearIssue(
            identifier=ticket_id,
            title=ticket_id,
            description="## Acceptance criteria\n\n- [ ] AC1: one\n",
            state="In Review",
            assignee="Owner",
        )


class FakeDod:
    """Counts reads and the most at once; ``on_read`` is what one read does before it answers."""

    def __init__(self, on_read: Callable[[str], None] | None = None) -> None:
        self.on_read = on_read
        self.order: list[str] = []
        self.done: list[str] = []
        self.calls: Counter[str] = Counter()
        self.running = 0
        self.peak = 0
        self.lock = threading.Lock()

    def run(
        self, ticket_id: str
    ) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
        with self.lock:
            self.order.append(ticket_id)
            self.calls[ticket_id] += 1
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            if self.on_read:
                self.on_read(ticket_id)
            else:
                time.sleep(0.05)
            return "r@abc:contracts/x.yaml", None, PASS
        finally:
            with self.lock:
                self.running -= 1
                self.done.append(ticket_id)


def _sources(
    dod: FakeDod, ids: list[str], state_dir: Path, width: int = 4, budget: int = 600
) -> LiveSprintCloserSources:
    sources = LiveSprintCloserSources(
        linear=cast(Any, FakeLinear(ids)),
        dod=cast(Any, dod),
        read_order=TicketReadOrder(state_dir),
        batch_width=width,
        run_budget_seconds=budget,
    )
    _beats(sources, timeout=600, interval=0.2)
    return sources


def _beats(sources: LiveSprintCloserSources, timeout: int, interval: float) -> None:
    sources.ticket_read_limits = stored_limits(timeout, interval)


def _plan(**kw: object) -> str:
    base: dict[str, object] = {
        "project_id": "p",
        "owner_assignees": ("Owner",),
        "actor": "test (none)",
        "retry_initial_seconds": 1,
        "activity_max_attempts": 2,
    }
    base.update(kw)
    return ModelSprintCloserPlan.model_validate(base).model_dump_json()


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping()
    try:
        yield environment
    finally:
        await environment.shutdown()


async def _run(
    env: WorkflowEnvironment, sources: LiveSprintCloserSources, plan: str
) -> tuple[ModelSprintCloserRunResult, WorkflowHistory]:
    acts = SprintCloserActivities(sources, CloserRunVerdict())
    with ThreadPoolExecutor(max_workers=8) as pool:
        async with Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[SprintCloserWorkflow],
            activities=[acts.list_tickets, acts.run_ticket, acts.run_verdict],
            activity_executor=pool,
        ):
            handle = await env.client.start_workflow(
                WORKFLOW_NAME, plan, id=f"slots-{uuid.uuid4()}", task_queue=QUEUE
            )
            raw = await asyncio.wait_for(handle.result(), timeout=90)
            history = await handle.fetch_history()
    return ModelSprintCloserRunResult.model_validate_json(raw), history


async def test_slow_ticket_holds_one_place_while_the_others_go_on(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    ids = _ids(9)
    others_read = threading.Event()
    went_on: list[bool] = []

    def read(ticket_id: str) -> None:
        if ticket_id == ids[0]:
            went_on.append(others_read.wait(timeout=8))
            return
        time.sleep(0.1)
        if len([i for i in dod.done if i != ids[0]]) >= 7:
            others_read.set()

    dod = FakeDod(read)
    result, _ = await _run(env, _sources(dod, ids, tmp_path), _plan())
    assert went_on == [True], "the other places waited for the slow ticket"
    assert dod.peak == 4
    assert all(dod.calls[i] == 1 for i in ids)
    assert [o.ticket_id for o in result.outcomes] == ids
    assert result.not_reached == ()


async def test_slow_ticket_holds_one_place_and_quick_tickets_all_end(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    ids = _ids(9)
    dod = FakeDod()
    result, _ = await _run(env, _sources(dod, ids, tmp_path), _plan())
    assert dod.peak <= 4
    assert dod.calls == Counter(ids)
    assert [o.ticket_id for o in result.outcomes] == ids
    assert result.not_reached == ()


async def test_slow_ticket_holds_one_place_but_none_starts_after_the_run_time(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    """Three reads are still running when the run's time passes and the fourth ends: nothing else starts."""
    ids = _ids(9)

    def read(ticket_id: str) -> None:
        time.sleep(3.5 if ticket_id == ids[3] else 5.0)

    dod = FakeDod(read)
    result, _ = await _run(env, _sources(dod, ids, tmp_path, budget=3), _plan())
    assert sorted(dod.order) == ids[:4]
    assert [o.ticket_id for o in result.outcomes] == ids[:4]
    assert all(o.error is None for o in result.outcomes)
    assert result.not_reached == tuple(ids[4:])


async def test_slow_ticket_holds_one_place_and_a_failed_one_frees_its_place(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    ids = _ids(9)

    def read(ticket_id: str) -> None:
        if ticket_id == ids[1]:
            raise RuntimeError(f"{ticket_id} unreadable")
        time.sleep(0.05)

    dod = FakeDod(read)
    result, _ = await _run(env, _sources(dod, ids, tmp_path, width=1), _plan())
    assert dod.calls[ids[1]] == 2
    assert all(dod.calls[i] == 1 for i in ids if i != ids[1])
    assert [o.ticket_id for o in result.outcomes] == ids
    assert "unreadable" in (result.outcomes[1].error or "")


@pytest.mark.parametrize("count", [2, 0])
async def test_slow_ticket_holds_one_place_with_fewer_tickets_than_places(
    env: WorkflowEnvironment, tmp_path: Path, count: int
) -> None:
    ids = _ids(count)
    dod = FakeDod()
    result, _ = await _run(env, _sources(dod, ids, tmp_path), _plan())
    assert dod.peak <= count
    assert [o.ticket_id for o in result.outcomes] == ids
    assert result.not_reached == ()
    assert result.run_verdict is not None
    assert (result.run_verdict.reason == "nothing_listed") is (count == 0)


async def test_cut_read_starts_again_after_its_worker_ended(
    env: WorkflowEnvironment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dead worker sends no heartbeat: the first attempt of two reads sends none and does not end in time."""
    ids = _ids(9)
    cut = {ids[0], ids[1]}
    release = threading.Event()
    real_heartbeat = activity.heartbeat
    first_attempts: set[str] = set()

    def heartbeat(*details: Any) -> None:
        if details[0] not in cut or activity.info().attempt > 1:
            real_heartbeat(*details)

    def read(ticket_id: str) -> None:
        if ticket_id in cut and ticket_id not in first_attempts:
            first_attempts.add(ticket_id)
            release.wait(timeout=12)
            return
        time.sleep(0.05)

    monkeypatch.setattr(activity, "heartbeat", heartbeat)
    dod = FakeDod(read)
    sources = _sources(dod, ids, tmp_path)
    _beats(sources, timeout=2, interval=0.2)
    started = time.monotonic()
    try:
        result, _ = await _run(env, sources, _plan(activity_timeout_seconds=60))
    finally:
        release.set()
    assert dod.calls == Counter(ids) + Counter(cut), "a cut read did not start again"
    assert time.monotonic() - started < 60
    assert [o.ticket_id for o in result.outcomes] == ids
    assert all(o.error is None for o in result.outcomes)


async def test_cut_read_starts_again_but_a_read_past_its_limit_does_not(
    tmp_path: Path,
) -> None:
    """On the real server: the time-skipping test server ignores which kind of time-out is not to be retried."""
    ids = _ids(6)
    slow = ids[2]

    def read(ticket_id: str) -> None:
        time.sleep(5 if ticket_id == slow else 0.05)

    dod = FakeDod(read)
    real = await WorkflowEnvironment.start_local()
    try:
        result, _ = await _run(
            real,
            _sources(dod, ids, tmp_path),
            _plan(activity_timeout_seconds=2, activity_max_attempts=3),
        )
    finally:
        await real.shutdown()
    assert dod.calls[slow] == 1, "a read slower than its limit was read again"
    by_id = {o.ticket_id: o for o in result.outcomes}
    assert list(by_id) == ids
    assert "time limit of 2 s" in (by_id[slow].error or "")
    assert result.run_verdict is not None
    assert (result.run_verdict.checked, result.run_verdict.errored) == (5, 1)


def _beat_times(sources: LiveSprintCloserSources, plan: str) -> list[float]:
    times: list[float] = []
    env = ActivityEnvironment()
    env.on_heartbeat = lambda *_: times.append(time.monotonic())
    env.run(
        SprintCloserActivities(sources, CloserRunVerdict()).run_ticket,
        plan,
        "OMN-1",
        0.2,
    )
    return times


def test_cut_read_starts_again_because_the_read_beats_and_stops(
    tmp_path: Path,
) -> None:
    dod = FakeDod(lambda _: time.sleep(1.0))
    times = _beat_times(_sources(dod, ["OMN-1"], tmp_path), _plan())
    assert len(times) >= 2, "the read sent no heartbeat beside it"
    ended = len(times)
    time.sleep(0.6)
    assert len(times) == ended, "the heartbeat went on after the read ended"


def test_cut_read_starts_again_and_the_beat_stops_at_the_read_limit(
    tmp_path: Path,
) -> None:
    dod = FakeDod(lambda _: time.sleep(2.5))
    started = time.monotonic()
    times = _beat_times(
        _sources(dod, ["OMN-1"], tmp_path), _plan(activity_timeout_seconds=1)
    )
    assert times, "the read sent no heartbeat beside it"
    assert max(times) - started < 1.5, "the heartbeat kept a hung read alive"


async def _store(document: dict[str, int] | None) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    if document is not None:
        await store.write_version(
            {
                "overlay_id": LIMITS_SETTING_ID,
                "document": cast(Any, document),
                "loaded_at": datetime.now(UTC).isoformat(),
            }
        )
    return store


def _marked(history: WorkflowHistory) -> bool:
    return any(
        SLOTS_MARKER in payload.data.decode()
        for event in history.events
        for payloads in event.marker_recorded_event_attributes.details.values()
        for payload in payloads.payloads
    )


async def test_running_workflow_survives_the_change_of_a_run_recorded_in_batches(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    recorded = json.loads(HISTORY.read_text(encoding="utf-8"))
    replayer = Replayer(workflows=[SprintCloserWorkflow])
    events = recorded["events"]
    scheduled = [
        n for n, e in enumerate(events) if "activityTaskScheduledEventAttributes" in e
    ]
    # Whole, and cut while the first batch runs: the worker changed in the middle of the run.
    for cut in (events, events[: scheduled[2] + 1]):
        await replayer.replay_workflow(
            WorkflowHistory.from_json("recorded", {"events": cut})
        )
    ids = _ids(3)
    _, history = await _run(env, _sources(FakeDod(), ids, tmp_path), _plan())
    assert _marked(history), "a new run does not mark that it reads in places"
    await replayer.replay_workflow(history)


async def test_running_workflow_survives_the_change_and_unreached_are_read_first(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    ids = _ids(6)
    loop = asyncio.get_running_loop()

    def outlast(_: str) -> None:
        asyncio.run_coroutine_threadsafe(
            env.sleep(timedelta(seconds=601)), loop
        ).result(timeout=30)

    dod = FakeDod(outlast)
    plan = _plan(activity_timeout_seconds=5000)
    sources = _sources(dod, ids, tmp_path, width=2)
    _beats(sources, timeout=5000, interval=0.2)
    first, history = await _run(env, sources, plan)
    assert _marked(history), "a new run does not mark that it reads in places"
    assert first.not_reached == tuple(ids[2:])
    again = _sources(dod, ids, tmp_path, width=2)
    _beats(again, timeout=5000, interval=0.2)
    second, _ = await _run(env, again, plan)
    assert [o.ticket_id for o in second.outcomes] == ids[2:4]


async def test_cut_read_starts_again_after_the_stored_silence(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    """The silence a ticket read is given is the stored one, and so is how often it beats."""
    ids = _ids(2)
    sources = _sources(FakeDod(), ids, tmp_path)
    sources.ticket_read_limits = stored_limits(timeout=47, interval=0.2)
    _, history = await _run(env, sources, _plan())
    scheduled = [
        e.activity_task_scheduled_event_attributes
        for e in history.events
        if e.activity_task_scheduled_event_attributes.activity_type.name
        == TICKET_ACTIVITY
    ]
    assert [a.heartbeat_timeout.ToSeconds() for a in scheduled] == [47, 47]


@pytest.mark.parametrize(
    ("document", "named"),
    [
        (None, "activity_heartbeat_timeout_seconds"),
        (
            {
                "activity_heartbeat_timeout_seconds": 60,
                "activity_heartbeat_interval_seconds": 10,
                "activity_heartbeat_intervall_seconds": 5,
            },
            "fields ['activity_heartbeat_intervall_seconds']",
        ),
        (
            {
                "activity_heartbeat_timeout_seconds": 60,
                "activity_heartbeat_interval_seconds": 0,
            },
            "fields ['activity_heartbeat_interval_seconds']",
        ),
        (
            {"activity_heartbeat_timeout_seconds": 60},
            "fields ['activity_heartbeat_interval_seconds']",
        ),
        (
            {"activity_heartbeat_interval_seconds": 10},
            "fields ['activity_heartbeat_timeout_seconds']",
        ),
        (
            {
                "activity_heartbeat_timeout_seconds": 10,
                "activity_heartbeat_interval_seconds": 10,
            },
            "fields ['<document>']",
        ),
    ],
)
async def test_cut_read_starts_again_only_with_stored_values_that_name_themselves(
    document: dict[str, int] | None, named: str
) -> None:
    store = await _store(document)
    with pytest.raises(NodeOverlayError) as refused:
        read_ticket_read_limits(store, environ={})
    assert LIMITS_SETTING_ID in str(refused.value)
    assert named in str(refused.value)


async def test_cut_read_starts_again_by_values_read_from_the_stored_record() -> None:
    store = await _store(
        {
            "activity_heartbeat_timeout_seconds": 47,
            "activity_heartbeat_interval_seconds": 9,
        }
    )
    limits = read_ticket_read_limits(store, environ={})
    assert (
        limits.activity_heartbeat_timeout_seconds,
        limits.activity_heartbeat_interval_seconds,
    ) == (47, 9)


async def test_cut_read_starts_again_or_the_run_is_refused_before_any_read(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    dod = FakeDod()
    sources = _sources(dod, _ids(3), tmp_path)

    def unstored() -> ModelSprintCloserLimits:
        raise NodeOverlayError(
            "the run needs activity_heartbeat_timeout_seconds",
            overlay_id=LIMITS_SETTING_ID,
        )

    sources.ticket_read_limits = unstored
    listed: list[str] = []

    class CountedListing(FakeLinear):
        def open_issue_ids(self, project_id: str) -> list[str]:
            listed.append(project_id)
            return super().open_issue_ids(project_id)

    sources.linear = cast(Any, CountedListing(_ids(3)))
    with pytest.raises(WorkflowFailureError) as failed:
        await _run(env, sources, _plan())
    assert "activity_heartbeat_timeout_seconds" in str(failed.value.cause.cause)
    assert listed == [], "the tickets were listed for a run that cannot read them"
    assert dod.calls == Counter()


def test_running_workflow_survives_the_change_and_its_reads_need_no_stored_value(
    tmp_path: Path,
) -> None:
    """A read a run in batches scheduled asks for no heartbeat, so it ends whether or not the record is stored."""
    dod = FakeDod()
    sources = _sources(dod, ["OMN-1"], tmp_path)

    def unstored() -> ModelSprintCloserLimits:
        raise AssertionError("an earlier run's read asked for the stored limits")

    sources.ticket_read_limits = unstored
    ActivityEnvironment().run(
        SprintCloserActivities(sources, CloserRunVerdict()).run_ticket, _plan(), "OMN-1"
    )
    assert dod.calls == Counter(["OMN-1"])


async def test_slow_ticket_holds_one_place_and_the_run_time_counts_from_its_start(
    env: WorkflowEnvironment, tmp_path: Path
) -> None:
    """A listing that uses up the run's time leaves nothing to start."""
    ids = _ids(5)
    loop = asyncio.get_running_loop()

    class SlowListing(FakeLinear):
        def open_issue_ids(self, project_id: str) -> list[str]:
            asyncio.run_coroutine_threadsafe(
                env.sleep(timedelta(seconds=601)), loop
            ).result(timeout=30)
            return super().open_issue_ids(project_id)

    dod = FakeDod()
    sources = _sources(dod, ids, tmp_path)
    sources.linear = cast(Any, SlowListing(ids))
    sources.ticket_read_limits = stored_limits()
    with pytest.raises(WorkflowFailureError) as failed:
        await _run(env, sources, _plan())
    assert dod.calls == Counter()
    # A run that checked nothing ends as failed and says how many it did not reach.
    assert "checked=0 errored=0 not_reached=5" in str(failed.value.cause)


async def test_cut_read_starts_again_on_the_real_server_that_keeps_the_time_out_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the real server honours which time-out is not retried, so a silent read is proven retried there."""
    ids = _ids(3)
    release = threading.Event()
    real_heartbeat = activity.heartbeat
    seen: set[str] = set()

    def heartbeat(*details: Any) -> None:
        if details[0] != ids[0] or activity.info().attempt > 1:
            real_heartbeat(*details)

    def read(ticket_id: str) -> None:
        if ticket_id == ids[0] and ticket_id not in seen:
            seen.add(ticket_id)
            release.wait(timeout=15)

    monkeypatch.setattr(activity, "heartbeat", heartbeat)
    dod = FakeDod(read)
    sources = _sources(dod, ids, tmp_path)
    sources.ticket_read_limits = stored_limits(timeout=2, interval=0.2)
    real = await WorkflowEnvironment.start_local()
    try:
        result, _ = await _run(
            real,
            sources,
            _plan(activity_timeout_seconds=60, activity_max_attempts=3),
        )
    finally:
        release.set()
        await real.shutdown()
    assert dod.calls == Counter(ids) + Counter([ids[0]])
    assert [o.error for o in result.outcomes] == [None, None, None]


@pytest.mark.parametrize("later", ["changed", "unreadable"])
async def test_cut_read_starts_again_by_the_limits_the_run_started_with(
    env: WorkflowEnvironment, tmp_path: Path, later: str
) -> None:
    """A record changed or aged out in the middle of a run does not touch that run's reads."""
    ids = _ids(2)
    dod = FakeDod(lambda _: time.sleep(4))
    sources = _sources(dod, ids, tmp_path, width=1)
    asked: list[int] = []

    def limits() -> ModelSprintCloserLimits:
        asked.append(1)
        if len(asked) == 1:
            return stored_limits(timeout=2, interval=0.2)()
        if later == "changed":
            return stored_limits(timeout=600, interval=90)()
        raise NodeOverlayError(
            "copy older than its bound", overlay_id=LIMITS_SETTING_ID
        )

    sources.ticket_read_limits = limits
    result, _ = await _run(
        env,
        sources,
        _plan(activity_timeout_seconds=60, activity_max_attempts=3),
    )
    assert dod.calls == Counter(ids)
    assert [o.error for o in result.outcomes] == [None, None]


_DOCUMENT: dict[str, JsonValue] = {
    "activity_heartbeat_timeout_seconds": 47,
    "activity_heartbeat_interval_seconds": 9,
}


@pytest.mark.parametrize(
    ("age", "refused"),
    [
        (timedelta(minutes=59), False),
        (timedelta(minutes=61), True),
        (None, True),
    ],
)
def test_cut_read_starts_again_by_a_host_copy_inside_its_bound_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    age: timedelta | None,
    refused: bool,
) -> None:
    """With no store declared the host's copy is read; none, or one past its bound, refuses and names the keys."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        inspect.unwrap(declared_source.resolve_declared_overlay_store),
    )
    now = datetime.now(UTC)
    root = _host_root(tmp_path)
    _write_keep_list(
        root,
        kept={LIMITS_SETTING_ID: {"stale_after_s": 3600, "on_stale": "read"}},
        loaded_at=now,
        written_at=now,
    )
    if age is not None:
        _write_record(
            root, LIMITS_SETTING_ID, _DOCUMENT, loaded_at=now, written_at=now - age
        )
    if not refused:
        limits = read_ticket_read_limits(now=now, environ={})
        assert limits.activity_heartbeat_timeout_seconds == 47
        return
    with pytest.raises(NodeOverlayError) as raised:
        read_ticket_read_limits(now=now, environ={})
    assert LIMITS_SETTING_ID in str(raised.value)
    assert "activity_heartbeat_interval_seconds" in str(raised.value)


async def test_cut_read_starts_again_by_the_store_the_process_declares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = await _store(
        {
            "activity_heartbeat_timeout_seconds": 47,
            "activity_heartbeat_interval_seconds": 9,
        }
    )
    monkeypatch.setattr(
        sprint_closer_closeout, "declared_store_from_inputs", lambda *_: store
    )
    assert read_ticket_read_limits(environ={}).activity_heartbeat_timeout_seconds == 47


async def test_cut_read_starts_again_once_the_record_is_first_set_whole() -> None:
    """A store that holds no record gets one by one ``document`` set, and the closer's model reads it."""
    handler, bus, _ = build({})
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": LIMITS_SETTING_ID,
                "key": "document",
                "value": _DOCUMENT,
                "actor": ACTOR,
            }
        )
    )
    stored = [json.loads(value) for _topic, _key, value in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == LIMITS_SETTING_ID)
    assert record["document"] == _DOCUMENT
