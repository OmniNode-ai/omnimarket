# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden and error chain for the goal-trace writer (OMN-20034, GC.11).

The writer is exercised through its real ``_project`` against an in-memory
stand-in for the two tables that applies the same statements the writer sends
(one handler per SQL constant of the writer module). The stand-in implements the
key, the conflict clause and the scope read; the real-Postgres read of AC3 is a
separate lab step.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from omnibase_infra.handlers.projection_failure_classification import is_content_failure
from omnibase_infra.runtime.auto_wiring.handler_wiring import (
    EVENTS_NOT_APPLICABLE_KEY,
    _extract_count,
    _extract_rows_refused,
    _extract_rows_upserted,
    _record_projection_apply,
)
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from omnibase_infra.runtime.health.projection_apply_flow import (
    APPLY_DIVERGENCE_MIN_CONSUMED,
    evaluate_projection_apply_flow,
)
from omnibase_infra.runtime.observability import (
    get_projection_apply_counters,
    reset_projection_apply_counters_for_test,
)

from omnimarket.enums.enum_dod_verify_status import EnumDodVerifyStatus
from omnimarket.nodes.node_projection_dod_verdict.models import ModelDodVerdictWire
from omnimarket.nodes.node_projection_goal_trace.handlers import (
    handler_goal_trace_writer as writer_module,
)
from omnimarket.nodes.node_projection_goal_trace.handlers.handler_goal_trace_writer import (
    GoalTraceProjectionWriter,
)

pytestmark = pytest.mark.unit

_NODE_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_goal_trace"
)
GOAL = UUID("11111111-1111-4111-8111-111111111111")
OTHER_GOAL = UUID("22222222-2222-4222-8222-222222222222")
T0 = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)


def _contract() -> dict[str, Any]:
    with open(_NODE_DIR / "contract.yaml") as handle:
        loaded: dict[str, Any] = yaml.safe_load(handle)
    return loaded


# Absent on a writer without the narrow path, so this file also runs there.
_GOAL_FREE_SQL = getattr(writer_module, "_SELECT_GOAL_FREE_SESSION", object())
_MARK_UNASSIGNED_SQL = getattr(writer_module, "_MARK_UNASSIGNED", object())


class _FakeDb:
    """In-memory goal_trace_events, goal_traces and claude_agent_spans."""

    def __init__(self) -> None:
        self.events: dict[tuple[str, str], dict[str, Any]] = {}
        self.traces: dict[UUID, tuple[Any, ...]] = {}
        self.spans: dict[tuple[str, str], dict[str, Any]] = {}
        self.statements: list[str] = []

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        self.statements.append(" ".join(query.split())[:48])
        if query is writer_module._SELECT_PARENT_SPAN:
            span = self.spans.get((params[0], params[1]))
            return [span] if span else []
        if query is writer_module._INSERT_EVENT:
            return self._insert(params)
        if query is writer_module._SELECT_SCOPE:
            return self._scope(params[0], set(params[1]))
        if query is _GOAL_FREE_SQL:
            return [{"goal_free": self._goal_free(*params)}]
        if query is _MARK_UNASSIGNED_SQL:
            record = self.events[(params[0], params[1])]
            if (
                record["goal_id"] is None
                and record["seq"] is None
                and record["assignment"] == "unassigned"
                and not record["id_conflict"]
            ):
                return []
            record.update(
                goal_id=None, seq=None, assignment="unassigned", id_conflict=False
            )
            return [{"event_id": params[0]}]
        if query is writer_module._UPDATE_ROW:
            record = self.events[(params[0], params[1])]
            record.update(
                goal_id=params[2],
                seq=params[3],
                assignment=params[4],
                id_conflict=params[5],
            )
            return [{"event_id": params[0]}]
        if query is writer_module._UPSERT_TRACE:
            self.traces[params[0]] = params
            return [{"goal_id": params[0]}]
        raise AssertionError(f"unexpected statement: {query[:60]}")

    def _insert(self, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        key = (params[0], params[1])
        parent = params[7]
        if key in self.events:
            stored = self.events[key]
            if stored["parent_agent_key"] is None and parent is not None:
                stored["parent_agent_key"] = parent
                return [{"event_id": params[0], "event_inserted": False}]
            return []
        names = [
            "event_id",
            "body_digest",
            "kind",
            "raw_goal_id",
            "parent_goal_id",
            "session_id",
            "agent_key",
            "parent_agent_key",
            "emitted_at",
            "revision",
            "replaces",
            "completed_at",
            "verdict",
            "item_hash",
        ]
        self.events[key] = {
            **dict(zip(names, params, strict=True)),
            "goal_id": None,
            "seq": None,
            "assignment": None,
            "id_conflict": False,
        }
        return [{"event_id": params[0], "event_inserted": True}]

    def _goal_free(self, session: str, event_id: str, digest: str) -> bool:
        in_session = [r for r in self.events.values() if r["session_id"] == session]
        no_goal = not any(
            r["raw_goal_id"] is not None
            or r["goal_id"] is not None
            or r["kind"] != "hook"
            for r in in_session
        )
        no_other_digest = not any(
            k[0] == event_id and k[1] != digest for k in self.events
        )
        return no_goal and no_other_digest

    def _scope(self, session: str | None, goals: set[UUID]) -> list[dict[str, Any]]:
        rows = []
        for record in self.events.values():
            if (
                (session is not None and record["session_id"] == session)
                or record["goal_id"] in goals
                or record["raw_goal_id"] in goals
            ):
                rows.append(
                    {
                        **record,
                        "stored_goal_id": record["goal_id"],
                        "stored_seq": record["seq"],
                        "stored_assignment": record["assignment"],
                        "stored_id_conflict": record["id_conflict"],
                    }
                )
        return rows


def _writer() -> GoalTraceProjectionWriter:
    return GoalTraceProjectionWriter(pool_settings=None)


_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "claude_hook_capture"


def _fixture(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (_FIXTURES / "events" / name).read_text("utf-8")
    )
    return loaded


def _hook(
    agent: str | None,
    minute: int,
    *,
    goal: UUID | None = None,
    session: str = "s1",
) -> dict[str, Any]:
    """A captured hook event derived from the producer's own fixture."""
    event = _fixture("PreToolUse.goal_binding.json" if goal else "PreToolUse.json")
    event["event_id"] = str(uuid4())
    event["emitted_at"] = (T0 + timedelta(minutes=minute)).isoformat()
    event["lineage"]["session_id"] = session
    event["lineage"]["agent_id"] = agent
    event["lineage"]["is_subagent"] = agent is not None
    event["lineage"]["tool_use_id"] = f"t{minute}"
    if goal:
        event["payload"]["goal_id"] = str(goal)
        event["payload"].pop("parent_goal_id")
    return event


def _trace_event(
    event_id: str, kind: str, minute: int, **fields: Any
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "kind": kind,
        "body_digest": f"d-{event_id}",
        "emitted_at": (T0 + timedelta(minutes=minute)).isoformat(),
        **fields,
    }


def _verdict(
    goal: UUID, revision: UUID, minute: int, *, failed: int = 0
) -> dict[str, Any]:
    """A completed verification, built through the producer's own wire model."""
    wire = ModelDodVerdictWire(
        correlation_id=uuid4(),
        ticket_id="OMN-20034",
        status=EnumDodVerifyStatus.VERIFIED,
        started_at=T0 + timedelta(minutes=minute - 1),
        completed_at=T0 + timedelta(minutes=minute),
        total_checks=3,
        verified_count=3 - failed,
        failed_count=failed,
        behavior_proving_count=2,
        goal_id=goal,
        contract_revision=revision,
    )
    return wire.model_dump(mode="json")


def _replay(db: _FakeDb, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    writer = _writer()

    async def run() -> list[dict[str, Any]]:
        return [await writer._project(db, "topic", m) for m in messages]

    return asyncio.run(run())


def _messages() -> list[dict[str, Any]]:
    revision = UUID("33333333-3333-4333-8333-333333333333")
    return [
        _trace_event(str(GOAL), "claim", 0, goal_id=str(GOAL)),
        _trace_event(str(revision), "revise", 1, goal_id=str(GOAL), replaces=str(GOAL)),
        _hook("lane", 2, goal=GOAL),
        _hook("lane", 3),
        _hook("lane", 4),
        _hook("lane", 5),
        _hook("stray", 6),
        _trace_event("close-1", "close", 7, goal_id=str(GOAL), revision=str(revision)),
        _verdict(GOAL, revision, 8, failed=1),
        _verdict(GOAL, revision, 9),
    ]


def _state(db: _FakeDb) -> dict[str, Any]:
    return {
        "events": {
            k: (v["goal_id"], v["seq"], v["assignment"], v["id_conflict"])
            for k, v in db.events.items()
        },
        "traces": {g: (p[9], p[14]) for g, p in db.traces.items()},
    }


# ---------------------------------------------------------------------- AC3


def test_the_writer_writes_rows_for_a_replay_and_a_second_replay_changes_nothing() -> (
    None
):
    """AC3 shape: the replay wrote its own rows for the goal; a redelivery adds none."""
    db = _FakeDb()
    messages = _messages()
    before = sum(1 for r in db.events.values() if r["goal_id"] == GOAL)
    first = _replay(db, messages)
    after = sum(1 for r in db.events.values() if r["goal_id"] == GOAL)
    assert before == 0
    assert after > before  # the falsifier: zero, or equal to before
    assert all(result["rows_upserted"] > 0 for result in first)
    assert db.traces[GOAL][9] == "done"  # the latest attempt of the closed revision

    state = _state(db)
    count = len(db.events)
    second = _replay(db, messages)
    assert len(db.events) == count
    assert all(result["event_inserted"] is False for result in second)
    assert _state(db) == state


def test_the_stray_agent_is_stored_unassigned_and_never_attached() -> None:
    db = _FakeDb()
    _replay(db, _messages())
    stray = [r for r in db.events.values() if r["agent_key"] == "s1:stray"]
    assert len(stray) == 1
    assert stray[0]["goal_id"] is None
    assert stray[0]["assignment"] == "unassigned"


def test_the_final_state_is_the_same_for_every_delivery_order() -> None:
    reference_db = _FakeDb()
    messages = _messages()
    _replay(reference_db, messages)
    reference = _state(reference_db)
    rng = random.Random(11)
    for _ in range(12):
        shuffled = list(messages) + [rng.choice(messages) for _ in range(3)]
        rng.shuffle(shuffled)
        db = _FakeDb()
        _replay(db, shuffled)
        assert _state(db) == reference


def test_a_binding_that_arrives_last_re_attaches_the_earlier_hooks() -> None:
    db = _FakeDb()
    early = [_hook("lane", i) for i in range(1, 4)]
    _replay(db, early)
    assert all(r["goal_id"] is None for r in db.events.values())
    results = _replay(db, [_hook("lane", 9, goal=GOAL)])
    assert all(r["goal_id"] == GOAL for r in db.events.values())
    assert (
        results[0]["rewritten_rows"] == 4
    )  # three re-attached, plus the binding row itself


def test_a_child_agent_joins_through_the_parent_the_span_table_names() -> None:
    db = _FakeDb()
    db.spans[("s1", "child")] = {
        "parent_agent_id": "lane",
        "parent_resolution": "resolved",
    }
    _replay(db, [_hook("lane", 1, goal=GOAL), _hook("child", 2)])
    child = next(r for r in db.events.values() if r["agent_key"] == "s1:child")
    assert child["goal_id"] == GOAL
    assert child["assignment"] == "ancestry"


# ---------------------------------------------------------------- error chain


def test_a_payload_that_is_no_source_is_refused_before_any_write() -> None:
    db = _FakeDb()
    with pytest.raises(ValueError, match=r"[a-z]"):
        _replay(db, [{"hello": "world"}])
    assert not db.events
    assert not db.statements


def test_a_content_bearing_trace_event_is_refused_before_any_write() -> None:
    db = _FakeDb()
    bad = _trace_event("x", "hook", 0, prompt="do the thing")
    with pytest.raises(ValueError, match=r"[a-z]"):
        _replay(db, [bad])
    assert not db.events


def test_a_verification_that_is_not_goal_scoped_writes_nothing_and_says_so() -> None:
    db = _FakeDb()
    message = _verdict(GOAL, uuid4(), 5)
    message.pop("goal_id")
    (result,) = _replay(db, [message])
    assert result["rows_upserted"] == 0
    assert result["skipped"] == "not goal-scoped"
    assert result["projection_noop_reason"] == "skipped"
    assert result["events_not_applicable"] == 1
    assert not db.events


def test_a_rehearsal_is_not_an_attempt() -> None:
    db = _FakeDb()
    message = _verdict(GOAL, uuid4(), 5)
    message["dry_run"] = True
    (result,) = _replay(db, [message])
    assert result["rows_upserted"] == 0
    assert result["events_not_applicable"] == 1
    assert not db.events


def test_the_same_id_with_another_body_is_kept_as_a_conflict() -> None:
    db = _FakeDb()
    one = _trace_event(str(GOAL), "claim", 0, goal_id=str(GOAL))
    two = {**one, "body_digest": "other-body"}
    _replay(db, [one, two])
    assert len(db.events) == 2
    assert all(r["id_conflict"] for r in db.events.values())
    assert db.traces[GOAL][13] == [str(GOAL)]


def test_two_goals_in_one_session_stay_apart() -> None:
    db = _FakeDb()
    _replay(
        db,
        [
            _hook("a", 1, goal=GOAL),
            _hook("b", 2, goal=OTHER_GOAL),
            _hook("a", 3),
            _hook("b", 4),
        ],
    )
    for record in db.events.values():
        expected = GOAL if record["agent_key"] == "s1:a" else OTHER_GOAL
        assert record["goal_id"] == expected


def test_every_delivery_order_of_a_small_chain_agrees() -> None:
    messages = [
        _hook("lane", 1, goal=GOAL),
        _hook("lane", 2),
        _trace_event(str(GOAL), "claim", 0, goal_id=str(GOAL)),
    ]
    states = []
    for ordering in itertools.permutations(messages):
        db = _FakeDb()
        _replay(db, list(ordering))
        states.append(_state(db)["traces"])
    assert all(s == states[0] for s in states)


# -------------------------------------------------------------- contract facts


def test_the_writer_declares_in_process_dispatch() -> None:
    """Undeclared, the shared runtime skips it and every message writes zero rows."""
    assert GoalTraceProjectionWriter.onex_runtime_inprocess_dispatch is True


def test_the_routing_dispatches_the_writer_alone() -> None:
    entries = _contract()["handler_routing"]["handlers"]
    assert [entry["handler"]["name"] for entry in entries] == [
        "GoalTraceProjectionWriter"
    ]
    assert _contract()["handler"]["class"] == "HandlerProjectionGoalTrace"


def test_the_writer_reads_its_topics_from_the_contract() -> None:
    writer = _writer()
    contract = _contract()
    assert writer.subscribe_topics == contract["event_bus"]["subscribe_topics"]
    assert len(writer.subscribe_topics) == 3
    assert writer.poison_dlq_topics == contract["event_bus"]["dlq_topics"]


def test_the_applied_event_is_the_terminal_event_and_the_only_one_published() -> None:
    """The output state the contract declares is the one topic the node publishes."""
    applied = "onex.evt.omnimarket.projection-goal-trace-applied.v1"
    contract = _contract()
    assert contract["terminal_event"] == applied
    assert contract["event_bus"]["publish_topics"] == [applied]
    assert contract["externally_consumed_topics"] == [applied]


def test_the_migration_creates_the_tables_the_contract_declares() -> None:
    sql = (_NODE_DIR / "migrations" / "0000_create_goal_trace_events.sql").read_text()
    for table in _contract()["db_io"]["db_tables"]:
        if table["access"] == "read":
            continue
        assert f"CREATE TABLE IF NOT EXISTS omninode_internal.{table['name']}" in sql
    assert "PRIMARY KEY (event_id, body_digest)" in sql


def test_the_adapter_accepts_what_the_capture_wire_accepts_and_refuses_what_it_refuses() -> (
    None
):
    """Producer and consumer pin each other, in both directions, fixture by fixture."""
    from omnimarket.nodes.node_projection_claude_hook_events.models import (
        ModelClaudeHookEventWire,
    )
    from omnimarket.nodes.node_projection_goal_trace.handlers.goal_trace_adapters import (
        to_trace_event,
    )

    accepted = refused = 0
    for path in sorted((_FIXTURES / "events").glob("*.json")):
        event = json.loads(path.read_text("utf-8"))
        if "hook_event_name" not in event:
            continue
        try:
            ModelClaudeHookEventWire.model_validate(event)
        except ValueError:
            with pytest.raises(ValueError, match=r"[a-z]"):
                to_trace_event(event)
            refused += 1
            continue
        traced = to_trace_event(event)
        assert traced is not None, path.name
        assert traced.event_id == event["event_id"]
        accepted += 1
    assert accepted > 10
    assert refused >= 1


def test_the_binding_fixture_binds_its_agent_to_the_stamped_goal() -> None:
    from omnimarket.nodes.node_projection_goal_trace.handlers.goal_trace_adapters import (
        to_trace_event,
    )

    traced = to_trace_event(_fixture("PreToolUse.goal_binding.json"))
    assert traced is not None
    assert str(traced.goal_id) == "0b8f5c1e-5d0c-4f43-9a52-3c7f1d2e9a10"
    assert str(traced.parent_goal_id) == "7a1d9e44-2b6f-4c8e-8f01-b5d3a9c60e27"
    plain = to_trace_event(_fixture("PreToolUse.json"))
    assert plain is not None
    assert plain.goal_id is None


# ---------------------------------------------------------------- OMN-26152


_HOT_SESSION = json.loads(
    (
        Path(__file__).resolve().parent
        / "fixtures"
        / "goal_trace_hot_session"
        / "recorded_2026-11-20.json"
    ).read_text("utf-8")
)["stored_state"]["hot_session"]


def _hot_session_shaped_db(events: int = 300) -> _FakeDb:
    """A session shaped like the recorded one: hook rows only, no goal, all unassigned."""
    assert _HOT_SESSION["rows_with_goal"] == 0
    assert set(_HOT_SESSION["kinds"]) == {"hook"}
    db = _FakeDb()
    _replay(db, [_hook(f"agent{i % 20}", i, session="hot") for i in range(events)])
    return db


def test_a_goal_less_hook_of_a_goal_free_session_reads_and_folds_no_scope() -> None:
    """Regression (OMN-26152): the recorded saturated session re-read and re-folded
    every row of the session for each new hook event; the narrow path reads none."""
    db = _hot_session_shaped_db()
    db.statements.clear()
    result = _replay(db, [_hook("agent3", 1000, session="hot")])[0]
    assert not any(
        s.startswith("SELECT event_id, body_digest, kind") for s in db.statements
    )
    assert result["scope_skipped"] is True
    assert result["event_inserted"] is True
    assert result["rows_upserted"] == 2  # the event, and its own unassigned mark
    assert result["goal_rows_written"] == 0
    assert not db.traces


def test_the_narrow_path_stores_the_same_rows_as_the_full_fold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages = [_hook(f"agent{i % 4}", i, session="hot") for i in range(40)]
    narrow = _FakeDb()
    _replay(narrow, messages)

    async def never(self: Any, db: Any, event: Any) -> bool:
        return False

    monkeypatch.setattr(
        GoalTraceProjectionWriter, "_is_goal_free_hook", never, raising=False
    )
    full = _FakeDb()
    _replay(full, messages)
    assert _state(narrow) == _state(full)
    assert all(
        (r["goal_id"], r["seq"], r["assignment"], r["id_conflict"])
        == (None, None, "unassigned", False)
        for r in narrow.events.values()
    )


def test_a_binding_after_a_goal_free_run_still_re_attaches_every_hook() -> None:
    db = _hot_session_shaped_db(30)
    results = _replay(db, [_hook("agent3", 2000, goal=GOAL, session="hot")])
    assert "scope_skipped" not in results[0]
    mine = [r for r in db.events.values() if r["agent_key"] == "hot:agent3"]
    assert mine
    assert all(r["goal_id"] == GOAL for r in mine)


def test_a_redelivery_on_the_narrow_path_changes_nothing() -> None:
    db = _hot_session_shaped_db(10)
    message = _hook("agent1", 500, session="hot")
    first, second = _replay(db, [message, message])
    assert first["event_inserted"] is True
    assert second["event_inserted"] is False
    assert second["rows_upserted"] == 0
    assert second["scope_skipped"] is True


def test_an_id_conflict_leaves_the_narrow_path_for_the_full_fold() -> None:
    db = _hot_session_shaped_db(5)
    message = _hook("agent1", 600, session="hot")
    other_digest = json.loads(json.dumps(message))
    other_digest["lineage"]["tool_use_id"] = "a-different-body"
    _replay(db, [message])
    results = _replay(db, [other_digest])
    pair = [r for r in db.events.values() if r["event_id"] == message["event_id"]]
    assert len(pair) == 2
    assert "scope_skipped" not in results[0]
    assert all(r["id_conflict"] for r in pair)


def test_a_redelivery_of_a_stored_hook_is_reported_as_a_refusal() -> None:
    """OMN-18992: the runtime reads this count, so the duplicate is no zero write."""
    db = _hot_session_shaped_db(10)
    message = _hook("agent1", 500, session="hot")
    first, second = _replay(db, [message, message])
    assert "rows_refused_by_ordering_guard" not in first
    assert second["rows_upserted"] == 0
    assert second["rows_refused_by_ordering_guard"] == 1


def test_a_redelivery_on_the_full_fold_that_writes_nothing_is_a_refusal() -> None:
    db = _hot_session_shaped_db(5)
    message = _hook("agent1", 600, session="hot")
    other_digest = json.loads(json.dumps(message))
    other_digest["lineage"]["tool_use_id"] = "a-different-body"
    _replay(db, [message, other_digest])
    (again,) = _replay(db, [message])
    assert "scope_skipped" not in again
    assert again["rows_upserted"] == 0
    assert again["rows_refused_by_ordering_guard"] == 1


def test_a_redelivery_that_writes_the_goal_row_again_is_not_a_refusal() -> None:
    db = _FakeDb()
    message = _hook("lane", 2, goal=GOAL)
    _, second = _replay(db, [message, message])
    assert second["rows_upserted"] >= 1
    assert "rows_refused_by_ordering_guard" not in second


def _failure_notice() -> dict[str, Any]:
    """The runtime's own boundary failure notice, as the kernel seam delivers it.

    Recorded from the dev runtime log of 2026-11-29: the notice rides the
    ``dod-verify-completed`` topic, and the seam adds ``_db``, ``_event_type``,
    ``_topic``, ``_partition`` and ``_offset`` to it before the writer sees it.
    """
    notice = ModelBoundaryFailureTerminal(
        correlation_id=uuid4(),
        failure_class="handler_error",
        retryable=False,
        failure_reason="node_dod_verify handler failed",
        origin_topic="onex.cmd.omnimarket.dod-verify-start.v1",
        terminalized_at=T0,
    ).model_dump(mode="json")
    return {
        **notice,
        "_db": object(),
        "_event_type": "dod-verify-completed",
        "_topic": "onex.evt.omnimarket.dod-verify-completed.v1",
        "_partition": 0,
        "_offset": 41,
    }


def test_a_runtime_failure_notice_is_declined_not_redelivered() -> None:
    db = _FakeDb()
    (result,) = _replay(db, [_failure_notice()])
    assert result["rows_upserted"] == 0
    assert result["skipped"] == "runtime failure notice"
    assert result["projection_noop_reason"] == "skipped"
    assert result["events_not_applicable"] == 1
    assert not db.events
    assert not db.statements


def test_a_payload_of_no_known_source_is_dead_lettered_not_redelivered() -> None:
    """The runtime withholds the offset for any failure but a validation one.

    A bare ``ValueError`` is read as a broken write path, so the same record
    came back on every poll (354 times in 40 minutes on dev).
    """
    db = _FakeDb()
    with pytest.raises(ValueError, match="neither a trace event") as raised:
        _replay(db, [{"unrelated": "payload"}])
    assert is_content_failure(raised.value)
    assert not is_content_failure(ValueError("positive control"))


# --------------------------------------------- OMN-18975 (AC9): health accounting


def _named_by_health(results: list[dict[str, Any]]) -> tuple[str, ...]:
    """The projections the runtime's apply-divergence rule names for these returns.

    Each result goes through the runtime's own accounting, so the keys the writer
    sends are the keys the runtime reads.
    """
    writer = _writer()
    reset_projection_apply_counters_for_test()
    try:
        for result in results:
            _record_projection_apply(
                handler_instance=writer,
                topic=writer.subscribe_topics[0],
                rows_upserted=_extract_rows_upserted(result),
                rows_refused=_extract_rows_refused(result),
                not_applicable=_extract_count(result, EVENTS_NOT_APPLICABLE_KEY),
                result=result,
            )
        window = get_projection_apply_counters().close_window()
    finally:
        reset_projection_apply_counters_for_test()
    verdict = evaluate_projection_apply_flow(
        windows=[window], registered_projections=[type(writer).__name__]
    )
    return verdict.diverging_projections


def _designed_skips(each: int) -> list[dict[str, Any]]:
    """``each`` failure notices, runs with no goal and dry runs, through the writer."""
    messages: list[dict[str, Any]] = []
    for minute in range(each):
        unscoped = _verdict(GOAL, uuid4(), minute + 1)
        unscoped.pop("goal_id")
        rehearsal = _verdict(GOAL, uuid4(), minute + 1)
        rehearsal["dry_run"] = True
        messages += [_failure_notice(), unscoped, rehearsal]
    return _replay(_FakeDb(), messages)


def _redelivered_hooks(count: int) -> list[dict[str, Any]]:
    """The returns for the second delivery of ``count`` stored hook events."""
    db = _FakeDb()
    hooks = [_hook("lane", i, session="redelivered") for i in range(count)]
    _replay(db, hooks)
    return _replay(db, hooks)


def test_designed_skips_beside_redelivered_hooks_do_not_name_the_writer() -> None:
    skips = _designed_skips(APPLY_DIVERGENCE_MIN_CONSUMED)
    assert _named_by_health(skips + _redelivered_hooks(10)) == ()


class _KeepsNoRowDb(_FakeDb):
    """A write path that answers the event insert and keeps no row."""

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        if query is writer_module._INSERT_EVENT:
            return [{"event_id": params[0], "event_inserted": False}]
        if query is _GOAL_FREE_SQL:
            return [{"goal_free": True}]
        if query is _MARK_UNASSIGNED_SQL:
            return []
        return await super().execute(query, *params)


def test_a_lost_write_beside_designed_skips_still_names_the_writer() -> None:
    lost = _replay(
        _KeepsNoRowDb(),
        [_hook("lane", i) for i in range(APPLY_DIVERGENCE_MIN_CONSUMED)],
    )
    skips = _designed_skips(APPLY_DIVERGENCE_MIN_CONSUMED)
    assert _named_by_health(skips + lost) == ("GoalTraceProjectionWriter",)


class _SameThreadPool:
    """The writer's pool host, running each message's work on ``db``."""

    def __init__(self, db: _FakeDb) -> None:
        self._db = db

    def run(self, work: Any) -> Any:
        return asyncio.run(work(self._db))


def test_the_runtime_entrypoint_keeps_the_key_and_a_lost_attempt_is_still_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``handle`` is what the runtime calls; a goal-scoped write lost there is owed."""
    writer = _writer()

    def deliver(db: _FakeDb, message: dict[str, Any]) -> dict[str, Any]:
        monkeypatch.setattr(writer, "_pool_host", _SameThreadPool(db))
        result: dict[str, Any] = writer.handle(message)
        return result

    unscoped = _verdict(GOAL, uuid4(), 1)
    unscoped.pop("goal_id")
    rehearsal = {**_verdict(GOAL, uuid4(), 1), "dry_run": True}
    skips = [deliver(_FakeDb(), m) for m in (_failure_notice(), unscoped, rehearsal)]
    assert [r.get(EVENTS_NOT_APPLICABLE_KEY) for r in skips] == [1, 1, 1]

    lost = [
        deliver(_KeepsNoRowDb(), _verdict(GOAL, uuid4(), minute + 1))
        for minute in range(APPLY_DIVERGENCE_MIN_CONSUMED)
    ]
    assert _named_by_health(skips + lost) == ("GoalTraceProjectionWriter",)


class _PoolDb(_FakeDb):
    """A fake the real pool host can open and close."""

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None


def test_the_key_survives_the_writers_own_pool_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``handle`` through the real pool host, not a stand-in for it."""
    monkeypatch.setattr(writer_module, "build_pool_adapter", lambda *_: _PoolDb())
    writer = _writer()
    try:
        result = writer.handle(_failure_notice())
    finally:
        writer.close_pool()
    assert result[EVENTS_NOT_APPLICABLE_KEY] == 1
