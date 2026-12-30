# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run of the closer reads the store again at its start and enforces those limits to its end (OMN-28660).

The store is read through the real cached lane resolver: only the bus underneath it is controlled.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from omnimarket.handlers import operating_limits
from omnimarket.handlers.overlay_store import bus_opener, store_bus_snapshot
from omnimarket.handlers.overlay_store.declared_source import _store_at
from omnimarket.models.model_bus_record import ModelBusRecord
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceUnverifiableCause,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_ticket_choice import (
    HandlerSprintCloserTicketChoice,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_ticket_list_read import (
    HandlerSprintCloserTicketListRead,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    DodVerifyCall,
    LinearTicketNode,
    LiveSprintCloserSources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    SprintCloserActivities,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelSprintCloserPlan,
    ModelSprintCloserTicketList,
)
from tests.helpers.operating_limits import CLOSER_LIMITS, limits
from tests.nodes.node_linear_snapshot_effect.test_rate_limit_backoff import (
    Clock,
)
from tests.nodes.node_linear_snapshot_effect.test_rate_limit_backoff import (
    Script as ListScript,
)
from tests.nodes.node_linear_snapshot_effect.test_rate_limit_backoff import (
    node as list_node,
)
from tests.nodes.node_linear_snapshot_effect.test_rate_limit_backoff import (
    page as list_page,
)
from tests.nodes.node_linear_snapshot_effect.test_rate_limit_backoff import (
    run as write_ticket_list,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    JUDGED,
    AllowingCloseout,
    approval_of,
    passing,
    stored_limits,
)

pytestmark = pytest.mark.unit

RECORD = "sprint_closer_limits"
# conftest replaces the process store for every test; this is the real one.
REAL_PROCESS_STORE = operating_limits._process_store
PLAN = ModelSprintCloserPlan(
    project_id="p",
    owner_assignees=("Owner",),
    actor="test (none)",
    dry_run=False,
    activity_timeout_seconds=10000,
)
DESCRIPTION = (
    "## Acceptance criteria\n\n"
    "- [ ] AC1: one -- falsifier: uv run pytest tests/test_one.py -q\n"
    "- [ ] AC2: integrated: on a lab host the change runs -- falsifier: "
    "on the lab host, read back, the change is not seen\n"
)


def values(**changed: object) -> dict[str, object]:
    return {**CLOSER_LIMITS, **changed}


A = values(
    verify_timeout_s=101,
    check_timeout_s=102,
    ticket_call_timeout_s=103,
    projection_read_timeout_s=104,
    batch_width=2,
    unrun_retry_wait_s=1,
    unrun_max_tries=3,
    unrun_write_reserve_s=5,
)
B = values(
    verify_timeout_s=201,
    check_timeout_s=202,
    ticket_call_timeout_s=203,
    projection_read_timeout_s=204,
    batch_width=7,
    unrun_retry_wait_s=2,
    unrun_max_tries=2,
    unrun_write_reserve_s=6,
)


class Bus:
    """The snapshot topic: each subscription replays the records as they are when it opens."""

    def __init__(self) -> None:
        self.records: dict[str, object] = {"other": {}}
        self.listens = 0
        self.fail = False
        self.after_replay: list[Callable[[], None]] = []

    def store(self, document: object) -> None:
        self.records[RECORD] = document

    def remove(self) -> None:
        self.records.pop(RECORD, None)

    async def subscribe(
        self, topic: str, on_message: Any, group_id: str | None = None
    ) -> Any:
        self.listens += 1
        if self.fail:
            raise ConnectionError("broker gone")
        for overlay_id, document in list(self.records.items()):
            record = {
                "overlay_id": overlay_id,
                "document": document,
                "loaded_at": datetime.now(UTC).isoformat(),
            }
            await on_message(SimpleNamespace(value=json.dumps(record).encode()))
        if self.after_replay:
            self.after_replay.pop(0)()

        async def stop() -> None:
            return None

        return stop


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Bus]:
    fake = Bus()
    monkeypatch.setattr(operating_limits, "_process_store", REAL_PROCESS_STORE)

    @asynccontextmanager
    async def open_bus(**_named: object) -> AsyncIterator[Bus]:
        yield fake

    monkeypatch.setattr(bus_opener, "open_lane_bus", open_bus)
    root = tmp_path / "roots" / "node_overlay_store_load_effect"
    root.mkdir(parents=True)
    (root / "overlay.yaml").write_text("bus: inmemory\nloaded_by: test\n")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setattr(
        "omnimarket.nodes.node_overlay_setting_set_effect."
        "runtime_overlay_setting_set._contract",
        lambda: {
            "config": {
                "group_prefix": "t",
                "read_window_s": 0.02,
                "read_idle_stop_s": 0.01,
                "read_max_window_s": 1,
                "read_tail_max_age_s": 3600,
            },
            "snapshot_read": {"topic": "t"},
        },
    )
    _store_at.cache_clear()
    yield fake
    _store_at.cache_clear()


class LinearBus:
    """The ticket write node's side of the bus: answers reads and records each call's time limit."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, float]] = []
        self.comments: dict[str, list[str]] = {}
        self.on_read: list[Callable[[], None]] = []
        self.description = DESCRIPTION

    def __call__(self, *, bus_lane: str, timeout_s: float) -> Any:
        def call(request: Any) -> Any:
            operation = request.operation.value
            ticket = request.ticket_id or ""
            self.calls.append((operation, ticket, timeout_s))
            result: dict[str, object] = {}
            if operation == "read":
                if self.on_read:
                    self.on_read.pop(0)()
                result = {
                    "ticket_id": ticket,
                    "title": ticket,
                    "description_body": self.description,
                    "ticket_status": "In Review",
                    "assignee": "Someone",
                    "judged": JUDGED,
                }
            elif operation == "list_open":
                result = {"candidate_ids": ["OMN-1", "OMN-2", "OMN-3"]}
            elif operation == "comment":
                self.comments.setdefault(ticket, []).append(request.body)
            return SimpleNamespace(
                failed=False, payload={"outcome": "completed", "result": result}
            )

        return call

    def timeouts(self, operation: str) -> list[float]:
        return [t for op, _, t in self.calls if op == operation]


@pytest.fixture
def linear(monkeypatch: pytest.MonkeyPatch) -> LinearBus:
    fake = LinearBus()
    monkeypatch.setattr(sprint_closer_sources, "bus_ticket_call", fake)
    return fake


class Dod(DodVerifyCall):
    """The real verifier call with its process replaced: it records what the process would be given."""

    seen: list[tuple[int | None, str | None]] = []

    def _run(
        self, ticket_id: str, cwd: Path
    ) -> tuple[int, dict[str, object] | None, str]:
        type(self).seen.append(
            (
                self.timeout_seconds,
                (self.child_env or {}).get("DOD_VERIFY_CHECK_TIMEOUT_S"),
            )
        )
        return 0, self.document(), ""

    def document(self) -> dict[str, object]:
        return passing()


class Stale(Dod):
    def document(self) -> dict[str, object]:
        state = passing()
        check = cast(list[dict[str, object]], state["checks"])[0]
        check["status"] = "skipped"
        check["unverifiable_cause"] = EnumEvidenceUnverifiableCause.PRODUCT_CLONE_STALE
        return state


@pytest.fixture(autouse=True)
def _reset_seen() -> None:
    Dod.seen = []


def closer(tmp_path: Path, **fields: Any) -> LiveSprintCloserSources:
    built: dict[str, Any] = {
        "linear": LinearTicketNode(
            BusTicketCall(approval=approval_of("OMN-1", "OMN-2", "OMN-3")), tmp_path
        ),
        "dod": Dod(home_root=tmp_path),
        "closeout": AllowingCloseout(),
        "ticket_read_limits": stored_limits(),
    }
    built.update(fields)
    return LiveSprintCloserSources(**built)


def planned(stored: dict[str, object]) -> ModelSprintCloserPlan:
    return PLAN.model_copy(update={"limits": limits(**stored)})


def listed(sources: LiveSprintCloserSources) -> ModelSprintCloserTicketList:
    activities = SprintCloserActivities(sources, cast(Any, None))
    raw = activities.list_tickets(PLAN.model_dump_json())
    return ModelSprintCloserTicketList.model_validate_json(raw)


def started(sources: LiveSprintCloserSources) -> dict[str, object]:
    """One run's start, as the list activity makes it: the limits it hands the run."""
    return cast(Any, listed(sources).limits).model_dump()


def test_run_start_reads_store_fresh_after_absent(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    sources = closer(tmp_path)
    with pytest.raises(Exception, match="LIMITS_UNREAD"):
        listed(sources)
    bus.store(CLOSER_LIMITS)
    assert started(sources) == CLOSER_LIMITS


def test_run_start_reads_store_fresh_after_change(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    bus.store(A)
    sources = closer(tmp_path)
    assert started(sources) == A
    bus.store(B)
    assert started(sources) == B


def test_run_start_reads_store_fresh_inside_a_running_loop(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    sources = closer(tmp_path)

    async def start() -> dict[str, object]:
        return started(sources)

    bus.store(A)
    assert asyncio.run(start()) == A
    bus.store(B)
    assert asyncio.run(start()) == B


def test_run_start_reads_store_fresh_once_per_run(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    bus.store(A)
    sources = closer(tmp_path)
    plan = planned(started(sources))
    for ticket in ("OMN-1", "OMN-2", "OMN-3"):
        sources.run_ticket(plan, ticket)
    assert bus.listens == 1


def test_run_start_reads_store_fresh_for_each_of_two_starts_at_once(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    sources = closer(tmp_path)
    got: dict[str, dict[str, object]] = {}
    paused, resume = threading.Event(), threading.Event()

    def hold() -> None:
        paused.set()
        assert resume.wait(10)

    bus.store(A)
    bus.after_replay.append(hold)
    first = threading.Thread(
        target=lambda: got.update(
            a=started(sources),
        )
    )
    first.start()
    assert paused.wait(10)
    bus.store(B)
    got["b"] = started(sources)
    resume.set()
    first.join(10)

    assert (got["a"], got["b"]) == (A, B)
    # B started later: its width stands although A finished reading after it.
    assert cast(Any, sources.limits).batch_width == B["batch_width"]


@pytest.mark.parametrize(
    ("broken", "named"),
    [
        ("missing", tuple(CLOSER_LIMITS)),
        ("malformed", ("batch_width", "verify_timeout_s")),
        ("unanswered", tuple(CLOSER_LIMITS)),
    ],
)
def test_failed_fresh_read_refuses_and_uses_no_old_value(
    broken: str,
    named: tuple[str, ...],
    bus: Bus,
    linear: LinearBus,
    tmp_path: Path,
) -> None:
    bus.store(A)
    sources = closer(tmp_path)
    # The process's cached reader holds A, and so does the run before.
    assert operating_limits.read_limits(RECORD, type(limits())).model_dump() == A
    assert started(sources) == A
    if broken == "missing":
        bus.remove()
    elif broken == "malformed":
        bus.store(values(batch_width=0, verify_timeout_s="soon"))
    else:
        bus.fail = True

    with pytest.raises(Exception, match="LIMITS_UNREAD") as refused:
        started(sources)
    keys = str(refused.value).partition("keys=")[2].partition(":")[0]
    assert set(keys.split(",")) == set(named)

    bus.fail = False
    bus.store(B)
    assert started(sources) == B


def test_failed_fresh_read_refuses_by_position_with_a_warm_cursor(
    bus: Bus, linear: LinearBus, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader by position keeps its shared cursor; a read that cannot reach the end refuses."""
    end_reached = [True]

    class Session:
        def __init__(self, start: int) -> None:
            self.offset = start

        async def poll(self, *, max_records: int, wait_s: float) -> list[Any]:
            if not end_reached[0]:
                raise ConnectionError("broker gone")
            if self.offset:
                return []
            self.offset = 1
            record = {
                "overlay_id": RECORD,
                "document": A,
                "loaded_at": datetime.now(UTC).isoformat(),
            }
            return [
                ModelBusRecord(
                    topic="t",
                    partition=0,
                    offset=0,
                    key=None,
                    value=json.dumps(record).encode(),
                )
            ]

    class Reader:
        @asynccontextmanager
        async def open(
            self, topics: Sequence[str], start: Sequence[Any]
        ) -> AsyncIterator[Session]:
            yield Session(start[0].offset if start else 0)

    monkeypatch.setattr(
        store_bus_snapshot, "log_reader_of", lambda _bus: (Reader(), "broker")
    )
    monkeypatch.setattr(
        store_bus_snapshot,
        "reader_cursor_path",
        lambda _environ, _broker: tmp_path / "cursor.json",
    )
    sources = closer(tmp_path)
    assert started(sources) == A
    end_reached[0] = False
    with pytest.raises(Exception, match="LIMITS_UNREAD"):
        started(sources)


def test_run_start_reads_store_fresh_only_at_a_start_not_on_the_other_paths(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    bus.store(A)
    sources = closer(tmp_path)
    sources.start_run()
    bus.store(B)
    sources.run_ticket(PLAN, "OMN-1")
    sources.run_ticket(PLAN, "OMN-2")
    sources.list_tickets(PLAN)
    assert bus.listens == 1
    assert Dod.seen[0][0] == A["verify_timeout_s"]


def test_run_keeps_its_own_limits_while_another_run_starts(
    bus: Bus,
    linear: LinearBus,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    monkeypatch.setattr(sprint_closer_sources.time, "sleep", waits.append)
    bus.store(A)
    sources = closer(tmp_path, dod=Stale(home_root=tmp_path))
    plan = planned(started(sources))

    def start_b() -> None:
        bus.store(B)
        started(sources)

    linear.on_read.append(start_b)
    sources.run_ticket(plan, "OMN-1")

    assert Dod.seen
    assert set(Dod.seen) == {(A["verify_timeout_s"], str(A["check_timeout_s"]))}
    assert linear.timeouts("read")
    assert linear.timeouts("comment")
    assert {t for _, ticket, t in linear.calls if ticket == "OMN-1"} == {
        A["ticket_call_timeout_s"]
    }
    assert waits == [A["unrun_retry_wait_s"]] * 2
    assert cast(Any, sources.limits).batch_width == B["batch_width"]


def test_run_lists_with_no_ticket_call_and_publishes_no_width(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    bus.store(A)
    sources = closer(tmp_path)
    plan_a = planned(started(sources))
    bus.store(B)
    started(sources)
    linear.calls.clear()

    sources.list_tickets(plan_a)

    # The list step reads the hourly list, not a project: no ticket call, and a run's width stays the latest start's.
    assert linear.calls == []
    assert cast(Any, sources.limits).batch_width == B["batch_width"]


def test_run_reads_the_three_projections_with_its_own_time_while_another_starts(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    class LabCheck(Dod):
        def document(self) -> dict[str, object]:
            state = passing()
            check = cast(list[dict[str, object]], state["checks"])[0]
            check["lab_commands"] = ["uv run pytest tests/test_one.py -q"]
            return state

    windows: dict[str, list[float]] = {}

    def reader(name: str, answer: Any) -> Callable[..., Any]:
        def read(*window_s: float) -> Any:
            windows.setdefault(name, []).extend(window_s)
            return answer

        return read

    bus.store(A)
    sources = closer(
        tmp_path,
        dod=LabCheck(home_root=tmp_path),
        integration_rows=reader("rows", ()),
        criterion_readings=reader("readings", ()),
        recorded_runs=reader("runs", ((), ())),
    )
    plan = planned(started(sources))

    def start_b() -> None:
        bus.store(B)
        started(sources)

    linear.on_read.append(start_b)
    outcome = sources.run_ticket(plan, "OMN-1")

    window = A["projection_read_timeout_s"]
    assert windows == {"rows": [window], "readings": [window], "runs": [window]}
    assert outcome.integration_rows_error is None


def test_run_keeps_its_own_verdict_states_to_the_closeout(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    """Two activities of one ticket: the second reads its checks between the first's reading and closeout."""
    linear.description = (
        "- [ ] AC1: one -- falsifier: uv run pytest tests/test_one.py\n"
    )
    marks = iter(("first", "second"))
    asked: list[object] = []

    class Marked(Dod):
        def document(self) -> dict[str, object]:
            state = passing()
            state["mark"] = next(marks)
            return state

    class Closeout(AllowingCloseout):
        def ask(self, **facts: Any) -> Any:
            asked.append(facts["dod_state"]["mark"])
            return super().ask(**facts)

    again: list[Callable[[], object]] = []

    def rows(*_window_s: float) -> Sequence[bytes]:
        if again:
            again.pop()()
        return ()

    sources = closer(
        tmp_path,
        dod=Marked(home_root=tmp_path),
        closeout=Closeout(),
        integration_rows=rows,
    )
    plan = planned(A).model_copy(update={"dry_run": True})
    again.append(lambda: sources.run_ticket(plan, "OMN-1"))
    sources.run_ticket(plan, "OMN-1")

    assert asked == ["second", "first"]


def test_run_activities_share_the_comment_file_lock(
    bus: Bus, linear: LinearBus, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two activities comment at once on the one file: both entries stay."""
    sources = closer(tmp_path)
    plan = planned(A)
    real_write = sprint_closer_sources.write_state
    both_reading = threading.Barrier(2)

    def slow_write(path: Path, data: Any) -> None:
        # Without a shared lock the two writers hold stale copies here and one entry is lost.
        if path.name == sprint_closer_sources.STATE_FILE:
            threading.Event().wait(0.2)
        real_write(path, data)

    monkeypatch.setattr(sprint_closer_sources, "write_state", slow_write)

    def run(ticket: str) -> None:
        both_reading.wait(10)
        sources.run_ticket(plan, ticket)

    threads = [threading.Thread(target=run, args=(t,)) for t in ("OMN-1", "OMN-2")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    stored = json.loads((tmp_path / sprint_closer_sources.STATE_FILE).read_text())
    assert sorted(stored) == ["OMN-1", "OMN-2"]


LIST_SETTING = "sprint_closer_ticket_list"


def test_ticket_list_unread_until_the_age_stored_after_the_worker_started_is_read(
    bus: Bus, linear: LinearBus, tmp_path: Path
) -> None:
    """The age of the hourly list is read at each run from the store the limits are read from (OMN-28333)."""
    folder = tmp_path / "plans"
    path = Path(
        write_ticket_list(
            folder, ListScript(list_page([list_node(1)])), Clock(datetime.now(UTC))
        ).path
    )
    read_ten_minutes_ago = datetime.now(UTC).timestamp() - 600
    os.utime(path, (read_ten_minutes_ago, read_ten_minutes_ago))
    bus.store(A)
    sources = closer(
        tmp_path,
        ticket_list_dir=str(folder),
        ticket_list=HandlerSprintCloserTicketListRead(),
        ticket_choice=HandlerSprintCloserTicketChoice(),
    )

    assert "ticket_list_max_age_s" in (listed(sources).list_unread or "")

    bus.records[LIST_SETTING] = {"ticket_list_max_age_s": 3600}
    answered = listed(sources)
    assert (answered.list_unread, answered.listed) == (None, 1)

    bus.records[LIST_SETTING] = {"ticket_list_max_age_s": 60}
    assert "stale" in (listed(sources).list_unread or "")
