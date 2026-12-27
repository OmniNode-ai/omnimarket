# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28551: the function loop's tries, kept apart from the weekly numbers and from live routing.

Expected table contents, written from the ticket before the code:

| events sent | rows of eval_item_scores | refused | eval_run_rates |
|---|---|---|---|
| one rsd try, twice | 1, at its own scored_at and trace | none | 0 |
| empty provider; no size_band; unknown task set | 0 | one each, by reason | 0 |
| providers no_model, unknown | 2, engines no_model, unknown | none | 0 |
| two answers, one item and ordinal (rsd) | 1, the first | the second | 0 |
| the same two (weekly) | 1, the later | none | 1 per size label |
| ten failed local rsd tries | 10; context_roi_scores 0 | none | 0 |
| row of run A in the envelope of run A, then of run B | 1 | run_mismatch | 0 |
| rows of runs A and B in the envelope of run A | 1, run A's | run_mismatch | 0 |
| no trace digest | 0 | undecidable_answer | 0 |
| one trace digest, two diffs, no call ids | 1, the first | conflicting_answer | 0 |
| one instant written with two offsets | 1 | none | 0 |
| ordinals 1 and 2 | 2 | none | 0 |
| ordinal, replicate or prompt tokens as true, false, "1", 1.0, 1.5 | 0 | invalid_event | 0 |
| one such row between two good ones | 2 | invalid_event | 0 |
| the same values on a weekly row | as before | as before | as before |

The storage cases run over the in-memory store and through the real SQL (INTEGRATION_POSTGRES_*
settings; the real-database cases skip without a reachable database).
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import timedelta, timezone
from typing import Any, cast

import pytest

from omnimarket.enums.enum_projection_noop_reason import NOOP_REASON_KEY
from omnimarket.events.context_roi import (
    ModelAttemptReductionRow,
    ModelContextRoiRunResult,
)
from omnimarket.models.eval_item.model_eval_item_scored import scoring_id_of
from omnimarket.nodes.node_projection_context_roi.handlers.handler_projection_context_roi import (
    HandlerProjectionContextRoi,
)
from omnimarket.nodes.node_projection_eval_results.handlers.eval_results_store import (
    EvalResultsStore,
)
from omnimarket.nodes.node_projection_eval_results.handlers.handler_eval_results_writer import (
    EvalResultsProjectionWriter,
)
from omnimarket.nodes.node_projection_eval_results.handlers.handler_projection_eval_results import (
    HandlerProjectionEvalResults,
)
from omnimarket.nodes.node_projection_eval_results.models.model_eval_projection_io import (
    TOPIC_CODE_TRY,
    ModelEvalProjectionRequest,
    ModelEvalProjectionResult,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.routing.roi_overlay import build_roi_overlay
from tests.nodes.node_projection_eval_results.support import (
    TENANT,
    MemoryStore,
    at,
    code_event,
    deliver,
    make_writer,
    overlay,
    try_row,
)
from tests.test_omn24171_eval_results_real_postgres import _migrated_schema

TRACE = hashlib.sha256(b"trace of one try").hexdigest()
DLQ = "onex.dlq.omnimarket.projection-eval-results-malformed.v1"
#: The outcome digest the weekly row of ``_weekly_row`` had before this change, computed there.
WEEKLY_DIGEST = "3c2b5cbb15a099e99433a330fa1c0af5916f164a9d432c5fa22728795e435f92"


def _rsd_row(task: str = "item-1", **changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "task_set_id": "rsd",
        "scored_at": at(5).isoformat(),
        "trace_sha256": TRACE,
        "model_call_ids": ["call-b", "call-a"],
    }
    run_id = changes.pop("run_id", "rsd-run")
    return try_row(run_id, task, **(fields | changes))


def _weekly_row(**changes: Any) -> dict[str, Any]:
    return try_row("week-run", "item-1", **changes)


def _without(row: dict[str, Any], name: str) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != name}


def _event(*rows: dict[str, Any]) -> dict[str, Any]:
    """The producer's run-completed event, each row with exactly the keys it was given."""
    result = ModelContextRoiRunResult(
        run_id=rows[0]["run_id"],
        rows=tuple(ModelAttemptReductionRow.model_validate(r) for r in rows),
        total_trials=len(rows),
    )
    return result.model_dump(mode="json", exclude_unset=True)


def _feed(*events: dict[str, Any]) -> tuple[MemoryStore, list[Any], list[Any]]:
    store = MemoryStore()
    writer, published = make_writer(store)

    async def run() -> list[Any]:
        return [
            await deliver(writer, TOPIC_CODE_TRY, event, at(60 + n))
            for n, event in enumerate(events)
        ]

    return store, asyncio.run(run()), published


def _dead_letters(published: list[Any]) -> list[dict[str, Any]]:
    return [value for topic, value in published if topic == DLQ]


def test_an_rsd_try_is_stored_once_with_its_own_time_trace_and_calls() -> None:
    event = _event(_rsd_row())
    store, outcomes, published = _feed(event, event)

    (item,) = store.items.values()
    assert item.task_set_id == "rsd"
    assert item.scored_at == at(5)
    assert item.trace_sha256 == TRACE
    assert item.scoring_id == scoring_id_of(
        event_id=item.event_id, scored_at=at(5), trace_sha256=TRACE
    )
    assert item.model_call_ids == ("call-b", "call-a")
    assert [o["items_written"] for o in outcomes] == [1, 0]
    # The repeat owes no row and says so, or the runtime logs it as an ERROR.
    assert [o.get(NOOP_REASON_KEY) for o in outcomes] == [None, "skipped"]
    assert not _dead_letters(published)


def test_absent_and_empty_call_ids_are_stored_once_as_different_values() -> None:
    store, _, _ = _feed(
        _event(
            _without(_rsd_row("unknown-calls"), "model_call_ids"),
            _rsd_row("no-calls", model_call_ids=[]),
        )
    )

    held = {i.task_id: i.model_call_ids for i in store.items.values()}
    assert held == {"unknown-calls": None, "no-calls": ()}


@pytest.mark.parametrize(
    ("row", "reason", "named"),
    [
        (lambda: _rsd_row(provider=""), "unmapped_provider", "provider is empty"),
        (
            lambda: _without(_rsd_row(), "size_band"),
            "size_not_measured",
            "size_band",
        ),
        (lambda: _rsd_row(task_set_id="nightly"), "unknown_task_set", "nightly"),
        (lambda: _without(_rsd_row(), "scored_at"), "invalid_item", "scored_at"),
        (lambda: _weekly_row(provider="no_model"), "unmapped_provider", "no_model"),
    ],
)
def test_a_try_is_refused_or_named(
    row: Callable[[], dict[str, Any]], reason: str, named: str
) -> None:
    store, (outcome,), published = _feed(_event(row()))

    assert not store.items
    (refused,) = outcome["refused"]
    assert refused["reason"] == reason
    assert named in refused["detail"]
    assert len(_dead_letters(published)) == 1


def test_no_model_and_unknown_are_refused_or_named_and_count_for_no_model() -> None:
    store, (outcome,), _ = _feed(
        _event(
            _rsd_row("a", provider="no_model", model=""),
            _rsd_row("b", provider="unknown", model=""),
            _rsd_row("c"),
        )
    )

    engines = {i.task_id: i.engine.value for i in store.items.values()}
    assert engines == {"a": "no_model", "b": "unknown", "c": "local"}
    assert outcome["refused"] == []
    assert store.rates == []


@pytest.mark.parametrize("order", [("pass", "fail_check"), ("fail_check", "pass")])
def test_two_answers_one_ordinal_the_first_rsd_one_stays(
    order: tuple[str, str],
) -> None:
    first = _event(_rsd_row(verdict=order[0]))
    second = _event(_rsd_row(verdict=order[1], scored_at=at(6).isoformat()))
    store, outcomes, published = _feed(first, second, first)

    (item,) = store.items.values()
    assert item.passed is (order[0] == "pass")
    assert [r["reason"] for o in outcomes for r in o["refused"]] == [
        "conflicting_answer"
    ]
    # A refused answer is not a designed no-op; the repeat of the stored one is.
    assert [o.get(NOOP_REASON_KEY) for o in outcomes] == [None, None, "skipped"]
    assert len(_dead_letters(published)) == 1


def _fold(
    payload: dict[str, Any], standing: tuple[Any, ...] = ()
) -> ModelEvalProjectionResult:
    return HandlerProjectionEvalResults().handle(
        ModelEvalProjectionRequest(
            topic=TOPIC_CODE_TRY,
            payload=payload,
            observed_at=at(60),
            tenant_id=TENANT,
            lane="dev",
            host="h",
            install_revision="r",
            standing_items=standing,
        )
    )


@pytest.mark.parametrize("order", [("pass", "fail_check"), ("fail_check", "pass")])
def test_two_answers_one_ordinal_are_refused_by_the_fold(
    order: tuple[str, str],
) -> None:
    """The fold alone: the in-memory store would keep the first answer whatever it returned."""
    (stored,) = _fold(_event(_rsd_row(verdict=order[0]))).items
    later = _rsd_row(verdict=order[1], scored_at=at(6).isoformat())
    result = _fold(_event(later), (stored,))

    assert result.items == ()
    assert [r.reason.value for r in result.refused] == ["conflicting_answer"]


def test_two_answers_one_ordinal_in_one_event() -> None:
    store, (outcome,), _ = _feed(
        _event(_rsd_row(verdict="pass"), _rsd_row(verdict="fail_check"))
    )

    (item,) = store.items.values()
    assert item.passed is True
    assert [r["reason"] for r in outcome["refused"]] == ["conflicting_answer"]


def test_two_answers_one_ordinal_the_later_weekly_one_wins() -> None:
    store, outcomes, published = _feed(
        _event(_weekly_row(verdict="pass")), _event(_weekly_row(verdict="fail_check"))
    )

    (item,) = store.items.values()
    assert item.passed is False
    assert [o["refused"] for o in outcomes] == [[], []]
    assert not _dead_letters(published)


def _enveloped(run_id: str, *rows: dict[str, Any]) -> dict[str, Any]:
    """An event whose envelope names ``run_id`` whatever run its rows say."""
    return _event(*rows) | {"run_id": run_id}


def _reasons(outcomes: list[Any]) -> list[str]:
    return [r["reason"] for o in outcomes for r in o["refused"]]


def _offset(minutes: int, hours: int) -> str:
    return at(minutes).astimezone(timezone(timedelta(hours=hours))).isoformat()


#: (events sent, rows held, reasons refused): the run-identity cases, then the two that
#: were right before them.
IDENTITY_CASES: dict[str, tuple[list[dict[str, Any]], int, list[str]]] = {
    "one_row_of_run_a_delivered_under_a_then_b": (
        [
            _enveloped("run-a", _rsd_row(run_id="run-a")),
            _enveloped("run-b", _rsd_row(run_id="run-a")),
        ],
        1,
        ["run_mismatch"],
    ),
    "rows_of_runs_a_and_b_under_one_envelope": (
        [_enveloped("run-a", _rsd_row(run_id="run-a"), _rsd_row(run_id="run-b"))],
        1,
        ["run_mismatch"],
    ),
    "answers_without_call_ids_or_trace": (
        [
            _event(
                _without(
                    _without(_rsd_row(diff_hash=diff), "model_call_ids"),
                    "trace_sha256",
                )
            )
            for diff in ("a" * 64, "b" * 64)
        ],
        0,
        ["undecidable_answer", "undecidable_answer"],
    ),
    "answers_without_call_ids_told_apart_by_their_diff": (
        [
            _event(_without(_rsd_row(diff_hash=diff), "model_call_ids"))
            for diff in ("a" * 64, "b" * 64)
        ],
        1,
        ["conflicting_answer"],
    ),
    "one_instant_written_with_two_offsets": (
        [
            _event(_rsd_row(scored_at=_offset(5, 2))),
            _event(_rsd_row(scored_at=_offset(5, 0))),
            _event(_rsd_row(scored_at=_offset(5, -7))),
        ],
        1,
        [],
    ),
    "a_replay_gives_one_row": ([_event(_rsd_row())] * 2, 1, []),
    "ordinals_one_and_two_give_two_rows": (
        [_event(_rsd_row(try_ordinal=1)), _event(_rsd_row(try_ordinal=2))],
        2,
        [],
    ),
}


@pytest.mark.parametrize("case", IDENTITY_CASES)
def test_run_identity_stored_once(case: str) -> None:
    events, rows, reasons = IDENTITY_CASES[case]
    store, outcomes, published = _feed(*events)

    assert len(store.items) == rows
    assert _reasons(outcomes) == reasons
    assert len(_dead_letters(published)) == len(reasons)


def test_a_row_of_another_run_is_refused_by_name_stored_once() -> None:
    _, (outcome,), _ = _feed(_enveloped("run-a", _rsd_row(run_id="run-b")))

    (refused,) = outcome["refused"]
    assert "run-a" in refused["detail"]
    assert "run-b" in refused["detail"]


#: The whole-number fields of a stored item; the first two are also part of its identity.
WHOLE_NUMBER_FIELDS = ("try_ordinal", "replicate", "prompt_tokens")
NOT_WHOLE_NUMBERS: tuple[object, ...] = (True, False, "1", 1.0, 1.5)


def _sent_as(row: dict[str, Any], field: str, value: object) -> dict[str, Any]:
    """The producer's event with one value put on the wire as it is, past the row model."""
    event = _event(row)
    event["rows"][0][field] = value
    return event


@pytest.mark.parametrize("field", WHOLE_NUMBER_FIELDS)
@pytest.mark.parametrize("value", NOT_WHOLE_NUMBERS, ids=repr)
def test_whole_numbers_only_in_an_rsd_try(field: str, value: object) -> None:
    store, (outcome,), published = _feed(_sent_as(_rsd_row(), field, value))

    assert not store.items
    (refused,) = outcome["refused"]
    assert refused["reason"] == "invalid_event"
    assert refused["detail"].startswith(f"{field}: ")
    assert len(_dead_letters(published)) == 1


@pytest.mark.parametrize("field", WHOLE_NUMBER_FIELDS)
def test_whole_numbers_are_stored_as_sent(field: str) -> None:
    store, (outcome,), _ = _feed(_sent_as(_rsd_row(), field, 3))

    (item,) = store.items.values()
    assert getattr(item, field) == 3
    assert outcome["refused"] == []


def test_whole_numbers_refusal_leaves_the_neighbours() -> None:
    event = _event(_rsd_row("a"), _rsd_row("b"), _rsd_row("c"))
    event["rows"][1]["try_ordinal"] = True
    store, (outcome,), published = _feed(event)

    assert sorted(i.task_id for i in store.items.values()) == ["a", "c"]
    assert [r["reason"] for r in outcome["refused"]] == ["invalid_event"]
    assert len(_dead_letters(published)) == 1


@pytest.mark.parametrize("field", WHOLE_NUMBER_FIELDS)
@pytest.mark.parametrize("value", [True, "1", 1.0], ids=repr)
def test_whole_numbers_rule_is_not_the_weekly_one(field: str, value: object) -> None:
    store, (outcome,), _ = _feed(_sent_as(_weekly_row(), field, value))

    (item,) = store.items.values()
    assert getattr(item, field) == 1
    assert outcome["refused"] == []


@pytest.mark.integration
@pytest.mark.parametrize("case", IDENTITY_CASES)
async def test_run_identity_stored_once_in_the_table(case: str) -> None:
    events, rows, reasons = IDENTITY_CASES[case]
    async with _migrated_schema() as (db, _admin):
        writer, _ = await _postgres_writer(db)
        outcomes = [
            await deliver(writer, TOPIC_CODE_TRY, event, at(60 + n))
            for n, event in enumerate(events)
        ]
        held = await db.execute(
            "SELECT count(*) AS n FROM public.eval_item_scores", tenant=TENANT
        )

        assert held[0]["n"] == rows
        assert _reasons(outcomes) == reasons


async def _postgres_writer(db: Any) -> tuple[Any, list[tuple[str, bytes]]]:
    writer = EvalResultsProjectionWriter(overlay=overlay(), clock=lambda: at(100))
    cast(Any, writer)._db = db
    published: list[tuple[str, bytes]] = []

    async def publish(topic: str, value: bytes) -> None:
        published.append((topic, value))

    writer._publish_fn = publish
    return writer, published


@pytest.mark.integration
async def test_the_table_keeps_the_tries_stored_once() -> None:
    async with _migrated_schema() as (db, _admin):
        writer, _ = await _postgres_writer(db)
        event = _event(
            _without(_rsd_row("unknown-calls"), "model_call_ids"),
            _rsd_row("no-calls", model_call_ids=[]),
            _rsd_row("two-calls"),
        )
        first = await deliver(writer, TOPIC_CODE_TRY, event, at(60))
        again = await deliver(writer, TOPIC_CODE_TRY, event, at(61))
        rows = await db.execute(
            "SELECT task_id, model_call_ids::text AS calls, scored_at, trace_sha256 "
            "FROM public.eval_item_scores ORDER BY task_id",
            tenant=TENANT,
        )

        assert [(r["task_id"], r["calls"]) for r in rows] == [
            ("no-calls", "[]"),
            ("two-calls", '["call-b", "call-a"]'),
            ("unknown-calls", None),
        ]
        assert {(r["scored_at"], r["trace_sha256"]) for r in rows} == {(at(5), TRACE)}
        assert (first["items_written"], again["items_written"]) == (3, 0)
        assert again["refused"] == []
        assert again[NOOP_REASON_KEY] == "skipped"


@pytest.mark.integration
@pytest.mark.parametrize("order", [("pass", "fail_check"), ("fail_check", "pass")])
async def test_two_answers_one_ordinal_are_decided_in_sql_for_two_readers(
    order: tuple[str, str],
) -> None:
    """Each reader folded before the other wrote, so only the SQL can keep the second out."""
    async with _migrated_schema() as (db, _admin):
        store = EvalResultsStore(db)
        fold = HandlerProjectionEvalResults()
        applied = []
        for minute, verdict in enumerate(order, 5):
            payload = _event(
                _rsd_row(verdict=verdict, scored_at=at(minute).isoformat())
            )
            plan = fold.read_plan(TOPIC_CODE_TRY, payload, TENANT)
            result = fold.handle(
                ModelEvalProjectionRequest(
                    topic=TOPIC_CODE_TRY,
                    payload=payload,
                    observed_at=at(60),
                    tenant_id=TENANT,
                    lane="dev",
                    host="h",
                    install_revision="r",
                )
            )
            applied.append(await store.apply(plan, result))
        (row,) = await db.execute(
            "SELECT passed FROM public.eval_item_scores", tenant=TENANT
        )

        assert row["passed"] is (order[0] == "pass")
        assert [len(refused) for _, refused in applied] == [0, 1]


def test_weekly_rates_unchanged_in_memory() -> None:
    weekly = _event(_weekly_row())
    alone, _, _ = _feed(weekly)
    mixed, _, _ = _feed(
        weekly,
        _event(_rsd_row("item-2", run_id="week-run", verdict="fail_check")),
    )

    assert alone.tables().rates
    assert mixed.tables().rates == alone.tables().rates
    (digest,) = (i.outcome_digest for i in alone.items.values())
    assert digest == WEEKLY_DIGEST


@pytest.mark.integration
async def test_weekly_rates_unchanged_in_the_table() -> None:
    async def stored(db: Any) -> tuple[list[str], list[str]]:
        rates = await db.execute(
            "SELECT to_jsonb(r) - 'projection_cursor' - 'updated_at' - 'created_at' "
            "AS row FROM public.eval_run_rates r ORDER BY size_band",
            tenant=TENANT,
        )
        items = await db.execute(
            "SELECT outcome_digest FROM public.eval_item_scores "
            "WHERE task_set_id = 'code_eval_suite'",
            tenant=TENANT,
        )
        return [r["row"] for r in rates], [r["outcome_digest"] for r in items]

    async with _migrated_schema() as (db, _admin):
        writer, _ = await _postgres_writer(db)
        await deliver(writer, TOPIC_CODE_TRY, _event(_weekly_row()), at(60))
        alone = await stored(db)
        rsd = _event(_rsd_row("item-2", run_id="week-run", verdict="fail_check"))
        await deliver(writer, TOPIC_CODE_TRY, rsd, at(61))
        await deliver(writer, TOPIC_CODE_TRY, _event(_weekly_row()), at(60))

        assert alone[0]
        assert await stored(db) == alone
        assert alone[1] == [WEEKLY_DIGEST]


def _suppressed_after(rows: list[dict[str, Any]]) -> tuple[int, frozenset[str], Any]:
    db = InmemoryDatabaseAdapter()
    event = ModelContextRoiRunResult.model_validate(
        code_event("rsd-run", *rows)
    ).model_dump(mode="json")
    outcome = HandlerProjectionContextRoi().handle({**event, "_db": db})
    held = db.query("context_roi_scores")
    signal = build_roi_overlay(
        held,
        task_type="code",
        tier_of_endpoint=lambda _endpoint: "local",
        min_samples=5,
        success_floor=0.5,
    )
    return len(held), signal.suppressed_tiers, outcome


def test_routing_unchanged_by_ten_failed_rsd_tries() -> None:
    failed = {"verdict": "fail_check", "endpoint_ref": "local-coder"}
    marked = [_rsd_row(f"item-{n}", **failed) for n in range(10)]
    held, suppressed, outcome = _suppressed_after(marked)

    assert (held, suppressed) == (0, frozenset())
    assert outcome["projection_noop_reason"] == "skipped"

    control = [
        _without(row, "task_set_id") | {"correlation_id": f"weekly-{n}"}
        for n, row in enumerate(marked)
    ]
    held, suppressed, outcome = _suppressed_after(control)

    assert (held, suppressed) == (10, frozenset({"local"}))
    assert "projection_noop_reason" not in outcome
