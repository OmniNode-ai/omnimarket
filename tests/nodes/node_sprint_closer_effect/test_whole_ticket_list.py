# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer takes its tickets from the whole hourly ticket list, whatever their project (OMN-28333).

Each case reads a real list written by ``ModelLinearSnapshot``. A list that cannot be used ends the run with its
reason and no ticket is read; the tickets the list leaves out are counted by reason and add up with the chosen ones.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from temporalio.testing import WorkflowEnvironment

from omnimarket.handlers import operating_limits
from omnimarket.models.model_linear_snapshot import (
    ModelLinearSnapshot,
    ModelSnapshotAttachment,
    ModelSnapshotIssue,
)
from omnimarket.nodes.node_linear_snapshot_effect.handlers import (
    handler_linear_snapshot,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_falsifier,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_ticket_choice import (
    HandlerSprintCloserTicketChoice,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_ticket_list_read import (
    HandlerSprintCloserTicketListRead,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
    TicketReadOrder,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    WORKFLOW_NAME,
    SprintCloserActivities,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumLeftOutReason,
    ModelCriterionFalsifier,
    ModelSprintCloserPlan,
    ModelSprintCloserRunResult,
    ModelSprintCloserTicketList,
    ModelTicketChoice,
    ModelTicketChoiceRequest,
    ModelTicketListRead,
    ModelTicketListReadRequest,
    ModelTicketOutcome,
)
from tests.helpers.operating_limits import LimitsStore, limits
from tests.nodes.node_linear_snapshot_effect.test_rate_limit_backoff import (
    T0,
    Clock,
    Script,
    node,
    page,
    run,
    seed,
)
from tests.nodes.node_sprint_closer_effect import closer_seam
from tests.nodes.node_sprint_closer_effect.closer_seam import stored_limits
from tests.nodes.node_sprint_closer_effect.listed_seam import listed
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_workflow import (
    QUEUE as SCHEDULED_QUEUE,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_workflow import (
    _plan as scheduled_plan,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_workflow import (
    _worker as scheduled_worker,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
MAX_AGE = timedelta(hours=2)
RUNS = "- [ ] AC1: it works -- falsifier: `uv run pytest tests/test_one.py`"
ASKS_A_PERSON = "- [ ] AC2: it looks right -- falsifier: ask a person"


def _linked(status: str) -> ModelSnapshotAttachment:
    return ModelSnapshotAttachment(
        sourceType="github",
        metadata={"status": status, "url": "https://github.com/o/r/pull/1"},
    )


def _issue(
    number: int,
    *lines: str,
    attachments: tuple[ModelSnapshotAttachment, ...] | None = (),
    project: str = "",
    children: tuple[str, ...] | None = (),
) -> ModelSnapshotIssue:
    return ModelSnapshotIssue(
        id=f"OMN-{number}",
        title=f"ticket {number}",
        status="Backlog",
        statusType="backlog",
        assignee="me-id",
        project=project,
        projectId=project,
        updatedAt="2026-12-25T00:00:00Z",
        description="\n".join(lines),
        attachments=attachments,
        children=children,
    )


def _merged(number: int, *lines: str, **kw: Any) -> ModelSnapshotIssue:
    return _issue(number, *(lines or (RUNS,)), attachments=(_linked("merged"),), **kw)


def _snapshot(*issues: ModelSnapshotIssue) -> ModelLinearSnapshot:
    return ModelLinearSnapshot(operator="me-id", issues=issues)


def choose_tickets(
    snapshot: ModelLinearSnapshot, read_numbers: Mapping[str, int]
) -> ModelTicketChoice:
    return HandlerSprintCloserTicketChoice().handle(
        ModelTicketChoiceRequest(snapshot=snapshot, read_numbers=dict(read_numbers))
    )


@pytest.fixture(autouse=True)
def _at_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HandlerSprintCloserTicketListRead, "_now", lambda _self: NOW)


def _read(folder: Path) -> ModelTicketListRead:
    handler = HandlerSprintCloserTicketListRead()
    return handler.handle(ModelTicketListReadRequest(folder=str(folder)))


def _write_list(folder: Path, *issues: ModelSnapshotIssue, age: timedelta) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "linear-2026-12-25.json"
    path.write_text(_snapshot(*issues).model_dump_json(by_alias=True), "utf-8")
    stamp = (NOW - age).timestamp()
    os.utime(path, (stamp, stamp))
    _write_state(folder, good=NOW - age)
    return path


STATE_NAME = "linear-snapshot-state.json"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_state(folder: Path, *, good: datetime, **fields: object) -> None:
    """The writer's state document beside the list, saying when the tickets were last read well."""
    document: dict[str, object] = {
        "schema": "omni.linear-snapshot-state/1",
        "last_good_read_at": _stamp(good),
        "last_full_read_at": _stamp(good),
        "last_attempt_at": _stamp(NOW),
        "last_attempt_status": "stale",
        "last_attempt_reason": "",
        "age_s": 0,
    }
    document.update(fields)
    (folder / STATE_NAME).write_text(json.dumps(document), "utf-8")


class _Store:
    def __init__(self, document: Mapping[str, object] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "sprint_closer_ticket_list"
        return None if self.document is None else {"document": dict(self.document)}


_DECLARED: list[_Store] = []


@pytest.fixture(autouse=True)
def _declared_store(monkeypatch: pytest.MonkeyPatch) -> None:
    _DECLARED.clear()
    # The store the process names, or none: the age is read from it as the run limits are.
    monkeypatch.setattr(
        operating_limits,
        "_process_store",
        lambda **_: _DECLARED[-1] if _DECLARED else None,
    )


def _stored_age() -> _Store:
    return _Store({"ticket_list_max_age_s": int(MAX_AGE.total_seconds())})


class _NoTicketSystem:
    """Any read or write of a ticket is a failure of the case."""

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name == "run":
            # Not a ticket call: the run hands its time limit to the ticket node when it has one.
            raise AttributeError(name)
        raise AssertionError(f"the ticket system was asked for {name}")


def _sources(folder: Path, store: _Store) -> LiveSprintCloserSources:
    # The handler reads the store the process names.
    _DECLARED.append(store)
    return LiveSprintCloserSources(
        linear=cast(Any, _NoTicketSystem()),
        dod=cast(Any, _NoTicketSystem()),
        ticket_list_dir=str(folder),
        ticket_list=HandlerSprintCloserTicketListRead(),
        ticket_choice=HandlerSprintCloserTicketChoice(),
        limits_reader=lambda _own: limits(),
    )


def _plan(**kw: Any) -> ModelSprintCloserPlan:
    return ModelSprintCloserPlan(owner_assignees=("Owner",), actor="t (none)", **kw)


def test_whole_ticket_list_chooses_from_every_project_read_longest_ago_first() -> None:
    snapshot = _snapshot(
        _merged(1, project="alpha"),
        _merged(2, project="beta"),
        _merged(3, project="gamma"),
        _merged(4),
    )
    choice = choose_tickets(snapshot, {"OMN-1": 7, "OMN-3": 2})
    assert choice.ticket_ids == ("OMN-2", "OMN-4", "OMN-3", "OMN-1")
    assert choice.listed == 4
    assert choice.left_out == {}


@pytest.mark.parametrize(
    "extra",
    [
        "- [ ] AC1: it works twice -- falsifier: `uv run pytest tests/test_two.py`",
        "AC2: it also works, with no checkbox",
    ],
    ids=["stated_twice", "line_the_closer_cannot_read"],
)
def test_left_out_by_reason_requirement_the_closer_holds_is_not_judgeable(
    extra: str,
) -> None:
    choice = choose_tickets(_snapshot(_merged(1, RUNS, extra)), {})
    assert choice.ticket_ids == ()
    assert choice.left_out == {EnumLeftOutReason.REQUIREMENT_NOT_JUDGEABLE: 1}


def test_whole_ticket_list_takes_an_integrated_requirement_a_lab_reading_answers() -> (
    None
):
    integrated = "- [ ] AC2: integrated: it runs on the lab"
    choice = choose_tickets(_snapshot(_merged(1, RUNS, integrated)), {})
    assert choice.ticket_ids == ("OMN-1",)


def test_whole_ticket_list_is_what_a_run_reads(tmp_path: Path) -> None:
    _write_list(tmp_path, _merged(1, project="a"), _merged(2), age=timedelta())
    order = TicketReadOrder(tmp_path / "state")
    order.mark("OMN-1")
    sources = _sources(tmp_path, _stored_age())
    sources.read_order = order
    selection = sources.list_tickets(_plan(dry_run=False))
    assert selection.ticket_ids == ("OMN-2", "OMN-1")
    assert selection.list_read_at == "2026-12-25T01:00:00Z"
    assert selection.list_unread is None


def test_whole_ticket_list_takes_a_ticket_whose_linked_part_was_not_read() -> None:
    choice = choose_tickets(_snapshot(_issue(1, RUNS, attachments=None)), {})
    assert choice.ticket_ids == ("OMN-1",)


def test_whole_ticket_list_widens_when_the_reader_learns_a_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = _snapshot(_merged(1, RUNS, ASKS_A_PERSON))
    assert choose_tickets(ticket, {}).ticket_ids == ()
    real = sprint_closer_falsifier.parse_falsifier

    def learned(label: str, text: str) -> ModelCriterionFalsifier:
        if "ask a person" in text:
            return ModelCriterionFalsifier.model_construct(label=label, kind="asked")
        return real(label, text)

    monkeypatch.setattr(sprint_closer_falsifier, "parse_falsifier", learned)
    assert choose_tickets(ticket, {}).ticket_ids == ("OMN-1",)


def test_whole_ticket_list_is_not_read_for_a_run_with_named_tickets(
    tmp_path: Path,
) -> None:
    sources = _sources(tmp_path, _Store(None))
    selection = sources.list_tickets(_plan(ticket_ids=("OMN-9", "OMN-3")))
    assert selection.ticket_ids == ("OMN-9", "OMN-3")
    assert selection.list_unread is None
    assert selection.listed == 0


def test_whole_ticket_list_contract_names_no_project_and_no_age() -> None:
    section = runtime_sprint_closer.load_config()
    assert "project_id" not in section
    assert section["ticket_list_dir"] == ".claude_scratch/plans-today"
    assert "ticket_list_max_age_s" not in section
    assert "project_id" not in ModelSprintCloserPlan.model_fields


def _unread(folder: Path, store: _Store) -> str:
    selection = _sources(folder, store).list_tickets(_plan(dry_run=False))
    assert selection.ticket_ids == ()
    assert selection.list_unread
    return selection.list_unread


def test_ticket_list_unread_when_there_is_no_list(tmp_path: Path) -> None:
    assert "no linear-" in _unread(tmp_path, _stored_age())


def test_ticket_list_unread_when_it_is_one_second_too_old(tmp_path: Path) -> None:
    _write_list(tmp_path, _merged(1), age=MAX_AGE + timedelta(seconds=1))
    assert "stale" in _unread(tmp_path, _stored_age())


def test_whole_ticket_list_is_used_at_exactly_the_stored_age(tmp_path: Path) -> None:
    _write_list(tmp_path, _merged(1), age=MAX_AGE)
    assert _sources(tmp_path, _stored_age()).list_tickets(_plan()).ticket_ids == (
        "OMN-1",
    )


def test_ticket_list_unread_when_it_is_dated_in_the_future(tmp_path: Path) -> None:
    _write_list(tmp_path, _merged(1), age=-timedelta(seconds=1))
    assert "dated in the future" in _unread(tmp_path, _stored_age())


def test_ticket_list_unread_when_it_ends_in_the_middle(tmp_path: Path) -> None:
    path = _write_list(tmp_path, _merged(1), _merged(2), age=timedelta())
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 2])
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    assert "unparseable" in _unread(tmp_path, _stored_age())


def test_ticket_list_unread_when_a_ticket_is_on_it_twice(tmp_path: Path) -> None:
    _write_list(tmp_path, _merged(1), _merged(2), _merged(1), age=timedelta())
    assert "OMN-1 more than once" in _unread(tmp_path, _stored_age())


def test_ticket_list_unread_when_the_list_cannot_be_parsed(tmp_path: Path) -> None:
    path = _write_list(tmp_path, _merged(1), age=timedelta())
    path.write_text('{"operator": "me-id", "issues": [{}]}', "utf-8")
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    assert "unparseable" in _unread(tmp_path, _stored_age())


def test_ticket_list_unread_when_it_is_older_than_the_stored_age(
    tmp_path: Path,
) -> None:
    _write_list(tmp_path, _merged(1), age=MAX_AGE + timedelta(minutes=1))
    assert "stale" in _unread(tmp_path, _stored_age())


@pytest.mark.parametrize(
    "document", [None, {}, {"ticket_list_max_age_s": 0}, {"other": 1}]
)
def test_ticket_list_unread_when_the_age_could_not_be_read(
    tmp_path: Path, document: dict[str, object] | None
) -> None:
    _write_list(tmp_path, _merged(1), age=timedelta())
    assert "ticket_list_max_age_s" in _unread(tmp_path, _Store(document))


def test_ticket_list_unread_when_the_process_names_no_store(tmp_path: Path) -> None:
    _write_list(tmp_path, _merged(1), age=timedelta())
    read = _read(tmp_path)
    assert read.snapshot is None
    assert "ticket_list_max_age_s" in (read.unread or "")


def test_ticket_list_unread_ends_run_once_with_the_reason_and_a_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        runtime_sprint_closer,
        "live_sources",
        lambda _home: _sources(tmp_path, _stored_age()),
    )
    rc = runtime_sprint_closer.main(["run-once", "--omni-home", str(tmp_path)])
    assert rc != 0
    assert "no linear-" in capsys.readouterr().err


def test_left_out_by_reason_adds_up_to_the_whole_list() -> None:
    snapshot = _snapshot(
        _merged(1),
        _issue(2, RUNS, attachments=(_linked("open"), _linked("closed"))),
        _issue(3, RUNS),
        _merged(4, "no requirement here"),
        _merged(5, RUNS, ASKS_A_PERSON),
        _merged(6, children=("OMN-7",)),
        _issue(7, RUNS),
        _merged(8, children=("OMN-999",)),
    )
    choice = choose_tickets(snapshot, {})
    assert choice.ticket_ids == ("OMN-1", "OMN-8")
    assert choice.left_out == {
        EnumLeftOutReason.NO_MERGED_CHANGE: 3,
        EnumLeftOutReason.NO_LABELLED_REQUIREMENT: 1,
        EnumLeftOutReason.REQUIREMENT_NOT_JUDGEABLE: 1,
        EnumLeftOutReason.OPEN_CHILDREN: 1,
    }
    assert len(choice.ticket_ids) + sum(choice.left_out.values()) == choice.listed == 8


def test_left_out_by_reason_is_carried_to_the_result_of_run_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_list(tmp_path, _issue(3, RUNS), age=timedelta())
    monkeypatch.setattr(
        runtime_sprint_closer,
        "live_sources",
        lambda _home: _sources(tmp_path, _stored_age()),
    )
    rc = runtime_sprint_closer.main(["run-once", "--omni-home", str(tmp_path)])
    err = capsys.readouterr().err
    assert rc == 0
    assert '"listed":1' in err
    assert '"no_merged_change":1' in err
    assert '"list_read_at":"2026-12-25T01:00:00Z"' in err


def test_whole_ticket_list_takes_a_plan_recorded_with_a_project_and_drops_it() -> None:
    recorded = _plan().model_dump() | {"project_id": "p"}
    plan = ModelSprintCloserPlan.model_validate(recorded)
    assert "project_id" not in plan.model_dump()


def test_ticket_list_unread_by_a_live_run_by_hand_sends_no_owed_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent: list[object] = []
    sources = _sources(tmp_path, _stored_age())
    sources.readings_owed_publisher = sent.append
    monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _home: sources)
    monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", "Owner")
    rc = runtime_sprint_closer.main(
        ["run-once", "--live", "--omni-home", str(tmp_path)]
    )
    assert rc != 0
    assert sent == []
    assert "the ticket list was not read" in capsys.readouterr().err


def _from_the_list_to_the_write(
    tmp_path: Path, tracker: closer_seam.Linear
) -> ModelTicketOutcome:
    """A live run of one listed ticket: chosen from the list, then judged and written over the real write node."""
    sources = LiveSprintCloserSources(
        linear=closer_seam.linear_client(tracker, tmp_path, approved=("OMN-1",)),
        dod=cast(Any, closer_seam.Dod(closer_seam.passing())),
        closeout=closer_seam.AllowingCloseout(),
        limits_reader=lambda _own: limits(),
        **listed(["OMN-1"]),
    )
    plan = _plan(dry_run=False)
    ticket_ids = sources.list_tickets(plan).ticket_ids
    assert ticket_ids == ("OMN-1",)
    with pytest.MonkeyPatch.context() as environment:
        # The write node would admit the collaborator, so only the closer's own rule keeps the state.
        environment.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", "Owner,Collaborator")
        return sources.run_ticket(plan, ticket_ids[0])


def test_whole_ticket_list_never_moves_a_collaborators_ticket(tmp_path: Path) -> None:
    tracker = closer_seam.Linear(closer_seam.one_criterion(), assignee="Collaborator")
    outcome = _from_the_list_to_the_write(tmp_path, tracker)
    assert "transition" not in tracker.writes
    assert tracker.state == "In Review"
    assert outcome.state_set is None


def test_whole_ticket_list_control_the_owners_listed_ticket_is_set_done(
    tmp_path: Path,
) -> None:
    tracker = closer_seam.Linear(closer_seam.one_criterion())
    outcome = _from_the_list_to_the_write(tmp_path, tracker)
    assert outcome.state_set == "Done"


def test_whole_ticket_list_never_writes_a_ticket_closed_since_it_was_listed(
    tmp_path: Path,
) -> None:
    tracker = closer_seam.Linear(closer_seam.one_criterion())
    tracker.state = "Canceled"
    outcome = _from_the_list_to_the_write(tmp_path, tracker)
    assert tracker.writes == []
    assert outcome.state_set is None


def _minute_old_list(folder: Path) -> None:
    _write_list(folder, _merged(1), age=timedelta(minutes=1))


def test_ticket_list_unread_by_the_writers_state_one_second_too_old(
    tmp_path: Path,
) -> None:
    """A list copied forward is written now and was read long ago: the reading is what ages."""
    _minute_old_list(tmp_path)
    _write_state(tmp_path, good=NOW - MAX_AGE - timedelta(seconds=1))
    assert "stale" in _unread(tmp_path, _stored_age())


def test_whole_ticket_list_is_used_when_last_read_exactly_the_stored_age_ago(
    tmp_path: Path,
) -> None:
    _minute_old_list(tmp_path)
    _write_state(tmp_path, good=NOW - MAX_AGE)
    selection = _sources(tmp_path, _stored_age()).list_tickets(_plan())
    assert selection.ticket_ids == ("OMN-1",)
    assert selection.list_read_at == _stamp(NOW - MAX_AGE)


def test_ticket_list_unread_by_the_writers_state_when_it_is_newer_than_the_list(
    tmp_path: Path,
) -> None:
    """The state seen after a publication, the list before it: the older instant answers."""
    _write_list(tmp_path, _merged(1), age=MAX_AGE + timedelta(seconds=1))
    _write_state(tmp_path, good=NOW)
    assert "stale" in _unread(tmp_path, _stored_age())


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("absent", "no linear-snapshot-state.json"),
        ("unreadable", "not readable"),
        ("cut", "Invalid JSON"),
        ("schema", "schema"),
        ("missing", "last_good_read_at"),
        ("naive", "timezone"),
        ("future", "in the future"),
    ],
)
def test_ticket_list_unread_by_the_writers_state_when_it_cannot_answer(
    tmp_path: Path, damage: str, reason: str
) -> None:
    _minute_old_list(tmp_path)
    state = tmp_path / STATE_NAME
    if damage == "absent":
        state.unlink()
    elif damage == "unreadable":
        state.unlink()
        state.mkdir()
    elif damage == "cut":
        state.write_bytes(state.read_bytes()[:40])
    elif damage == "schema":
        _write_state(tmp_path, good=NOW, schema="omni.linear-snapshot-state/2")
    elif damage == "missing":
        document = json.loads(state.read_text("utf-8"))
        del document["last_good_read_at"]
        state.write_text(json.dumps(document), "utf-8")
    elif damage == "naive":
        _write_state(tmp_path, good=NOW, last_good_read_at="2026-12-25T00:59:00")
    else:
        _write_state(tmp_path, good=NOW + timedelta(seconds=1))
    assert reason in _unread(tmp_path, _stored_age())


def test_ticket_list_unread_by_the_writers_state_ends_run_once_as_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _minute_old_list(tmp_path)
    (tmp_path / STATE_NAME).unlink()
    monkeypatch.setattr(
        runtime_sprint_closer,
        "live_sources",
        lambda _home: _sources(tmp_path, _stored_age()),
    )
    rc = runtime_sprint_closer.main(["run-once", "--omni-home", str(tmp_path)])
    assert rc != 0
    assert f"no {STATE_NAME}" in capsys.readouterr().err


def test_ticket_list_unread_by_the_writers_state_at_no_step_of_a_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real writer, read after each file it writes: unread until its state describes the list again."""
    later = T0 + timedelta(minutes=2)
    seed(tmp_path)
    _DECLARED.append(_stored_age())
    monkeypatch.setattr(HandlerSprintCloserTicketListRead, "_now", lambda _self: later)
    real = handler_linear_snapshot._write_atomic
    # The files carry the writer's clock: the seeded list was written at T0, each new one two minutes on.
    listed_path = tmp_path / f"linear-{T0.date()}.json"
    os.utime(listed_path, (T0.timestamp(), T0.timestamp()))
    seen: list[tuple[str, str | None]] = []

    def write_then_read(path: Path, text: str) -> None:
        real(path, text)
        os.utime(path, (later.timestamp(), later.timestamp()))
        seen.append((path.name, _read(tmp_path).written_at))

    monkeypatch.setattr(handler_linear_snapshot, "_write_atomic", write_then_read)
    run(tmp_path, Script(page([node(3)])), Clock(later))
    names = [name for name, _ in seen]
    assert names[0] == names[-1] == STATE_NAME
    assert f"linear-{T0.date()}.json" in names[1:-1]
    assert [instant for _, instant in seen[:-1]] == [None] * (len(seen) - 1)
    assert seen[-1][1] == _stamp(later)


def test_ticket_list_unread_when_the_first_read_stopped_at_the_page_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real writer keeps the first pages as a partial list with a fresh read; that list is not the whole one."""
    result = run(tmp_path, Script(page([node(1)], more=True)), Clock(T0), max_pages=1)
    assert result.status == "partial"
    monkeypatch.setattr(HandlerSprintCloserTicketListRead, "_now", lambda _self: T0)
    os.utime(result.path, (T0.timestamp(), T0.timestamp()))
    assert "partial" in _unread(tmp_path, _stored_age())


def test_ticket_list_unread_when_the_newest_list_is_not_the_one_the_state_describes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A state younger than the list beside it says nothing about that list."""
    seed(tmp_path)
    monkeypatch.setattr(HandlerSprintCloserTicketListRead, "_now", lambda _self: T0)
    listed_path = tmp_path / f"linear-{T0.date()}.json"
    other = tmp_path / f"linear-{T0.date() + timedelta(days=1)}.json"
    other.write_text(_snapshot(_merged(9)).model_dump_json(by_alias=True), "utf-8")
    for path in (listed_path, other):
        os.utime(path, (T0.timestamp(), T0.timestamp()))
    assert "does not describe" in _unread(tmp_path, _stored_age())


def _not_a_merged_change(source: str) -> ModelSnapshotAttachment:
    return ModelSnapshotAttachment(sourceType=source, metadata={"status": "merged"})


async def test_left_out_by_reason_is_carried_to_the_result_of_a_scheduled_run(
    tmp_path: Path,
) -> None:
    """The scheduled workflow's own result carries what the list step counted (no ticket is chosen here)."""
    _write_list(
        tmp_path,
        _issue(3, RUNS),
        _merged(4, "no requirement here"),
        _issue(5, RUNS, attachments=(_not_a_merged_change("slack"),)),
        age=timedelta(minutes=1),
    )
    sources = _sources(tmp_path, _stored_age())
    sources.ticket_read_limits = stored_limits()
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        with ThreadPoolExecutor(max_workers=2) as pool:
            async with scheduled_worker(environment.client, sources, pool):
                raw = await environment.client.execute_workflow(
                    WORKFLOW_NAME,
                    scheduled_plan(dry_run=True),
                    id=f"closer-{uuid.uuid4()}",
                    task_queue=SCHEDULED_QUEUE,
                )
    result = ModelSprintCloserRunResult.model_validate_json(raw)
    assert result.listed == 3, "the scheduled result dropped `listed`"
    assert result.left_out == {
        EnumLeftOutReason.NO_MERGED_CHANGE: 2,
        EnumLeftOutReason.NO_LABELLED_REQUIREMENT: 1,
    }, "the scheduled result dropped `left_out`"
    assert result.list_read_at == _stamp(NOW - timedelta(minutes=1)), (
        "the scheduled result dropped `list_read_at`"
    )


def test_whole_ticket_list_is_read_by_the_sources_a_real_run_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``live_sources`` wires the list read and the choice over the registry root's list folder."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(tmp_path / "state"))
    store = LimitsStore()
    store.records["sprint_closer_ticket_list"] = {
        "ticket_list_max_age_s": int(MAX_AGE.total_seconds())
    }
    monkeypatch.setattr(operating_limits, "_process_store", lambda **_: store)
    _write_list(
        tmp_path / ".claude_scratch" / "plans-today",
        _merged(1),
        _issue(2, RUNS, attachments=(_not_a_merged_change("slack"),)),
        age=timedelta(),
    )
    sources = runtime_sprint_closer.live_sources(tmp_path)
    sources.ticket_read_limits = stored_limits()
    answered = ModelSprintCloserTicketList.model_validate_json(
        SprintCloserActivities(sources, cast(Any, None)).list_tickets(
            _plan().model_dump_json()
        )
    )
    assert answered.list_unread is None, (
        "the run could not read the list it was wired to"
    )
    assert answered.ticket_ids == ("OMN-1",), (
        "a merged attachment that is not a GitHub one counted as a merged change"
    )
    assert answered.listed == 2
