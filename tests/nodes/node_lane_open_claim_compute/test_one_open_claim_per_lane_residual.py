# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The append step only carries out what the decisions answer, and reads nothing on its own (OMN-28694)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.enums.enum_lane_open_claim import (
    EnumLaneAction,
    EnumLanePlanAction,
    EnumLaneReason,
)
from omnimarket.models.model_lane_open_claim import (
    ModelLaneCompletion,
    ModelLaneHistoryFact,
    ModelLaneOpenClaimCompletionComputeResult,
    ModelLaneOpenClaimPlanComputeResult,
    ModelLanePlan,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    PostgresLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    LANE_OPEN_CLAIM_PROTOCOL,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    bus_ledger_store,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreConnectionLostError,
    LedgerStoreUnavailableError,
)
from omnimarket.protocols.protocol_lane_open_claim import (
    ProtocolLaneOpenClaimCompletion,
    ProtocolLaneOpenClaimHistory,
    ProtocolLaneOpenClaimPlan,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_adapter import (
    apply_setting,
    replace_history_reads,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_row,
    new_lane,
    terminal_row,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_steps import (
    complete,
    outcome,
    plan,
    row,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_append import (
    Serves,
    database,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_second import (
    _accepted,
    _memory_serve,
    _message_row,
    _place,
    _send,
    _stamp,
    numbered_and_not,
)

__all__ = ["database", "numbered_and_not"]

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]


def _record_error() -> Any:
    """The typed error of an unreadable record; its absence is a red of its own."""
    found = getattr(bus_ledger_store, "LedgerStoreRecordError", None)
    assert found is not None, "the stores have no typed error for an unreadable record"
    return found


# --- R3: each store keeps its own order, as before this change ----------------------------------

_LATE_STAMP = _stamp(20)


def _sql(ledger: Serves, statement: str, *args: object) -> None:
    store: PostgresLedgerStore = ledger.stores[0]
    store._read("other", statement, *args)


def _set_order(
    ledger: Serves, run: str, row_type: str, minute: int, seq: int | None
) -> None:
    _sql(
        ledger,
        f"UPDATE {ledger.stores[0]._rows} SET row_ts = $1, ledger_seq = $2, "
        "ledger_seq_provisional = false WHERE row_type = $3 AND raw_row LIKE $4",
        datetime(2026, 12, 1, 10, minute, tzinfo=UTC),
        seq,
        row_type,
        f"%run={run}%",
    )


def _history_of(ledger: Serves, lane: str) -> list[tuple[str, int | None, int]]:
    store: PostgresLedgerStore = ledger.stores[0]
    return [
        (fact.text.split(" | ")[1], fact.ledger_seq, fact.db_time.minute)
        for fact in store.lane_history((lane,))
    ]


def test_one_open_claim_per_lane_residual_database_order_is_time_then_sequence(
    numbered_and_not: Serves,
) -> None:
    """Both rows carry one text stamp; the database time says CLAIM first, the sequence says TERMINAL first."""
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (1, terminal_row(lane, "rlane-e", _LATE_STAMP, _LATE_STAMP)),
        (2, claim_row(lane, "rlane-e", _LATE_STAMP)),
    )
    _set_order(ledger, "rlane-e", "CLAIM", 1, 2)
    _set_order(ledger, "rlane-e", "TERMINAL", 2, 1)
    assert _history_of(ledger, lane) == [("CLAIM", 2, 1), ("TERMINAL", 1, 2)]
    answer = ledger.send(_message_row(lane))
    assert answer.status == "refused", (answer.status, answer.message)
    assert f"msg-recipients-ended -- every recipient has ended: {lane} ended" in (
        answer.message
    )


def test_one_open_claim_per_lane_residual_a_row_without_a_number_leads_an_equal_time(
    numbered_and_not: Serves,
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (1, claim_row(lane, "rlane-a", _LATE_STAMP)),
        (None, terminal_row(lane, "rlane-a", _LATE_STAMP, _LATE_STAMP)),
    )
    assert [(kind, seq) for kind, seq, _ in _history_of(ledger, lane)] == [
        ("TERMINAL", None),
        ("CLAIM", 1),
    ]


def test_one_open_claim_per_lane_residual_admission_orders_by_number_itself(
    numbered_and_not: Serves,
) -> None:
    """The read's order does not decide admission: by number the TERMINAL (2) closes the CLAIM (1)."""
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (1, claim_row(lane, "rlane-a-1", _stamp(0))),
        (2, terminal_row(lane, "rlane-a-1", _stamp(1), _stamp(0))),
    )
    _set_order(ledger, "rlane-a-1", "TERMINAL", 0, 2)
    _set_order(ledger, "rlane-a-1", "CLAIM", 5, 1)
    _accepted(ledger.send(claim_row(lane, "rlane-new", _stamp(50))))


def test_one_open_claim_per_lane_residual_memory_order_is_append_order() -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "off")
    lane = new_lane()
    _accepted(_send(handler, terminal_row(lane, "rlane-e", _LATE_STAMP, _LATE_STAMP)))
    _accepted(_send(handler, claim_row(lane, "rlane-e", _LATE_STAMP)))
    facts = store.lane_history((lane,))
    assert [(f.text.split(" | ")[1], f.ledger_seq) for f in facts] == [
        ("TERMINAL", 1),
        ("CLAIM", 2),
    ]
    _accepted(_send(handler, _message_row(lane)))


def test_one_open_claim_per_lane_residual_the_port_promises_no_order() -> None:
    doc = bus_ledger_store.ProtocolBusLedgerStore.lane_history.__doc__ or ""
    assert "No order is promised" in doc, doc
    assert "Rows without a sequence come first" not in doc


# --- R4: the receipt shows the reason the plan answers -------------------------------------------


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"setting": "unread"}, "setting-unread"),
        ({"setting": "refuse", "storage": "file"}, "not-judged-here"),
        ({"setting": "off"}, None),
        ({"setting": "absent"}, None),
        ({"setting": "not-read"}, None),
        ({"setting": "refuse"}, None),
        ({"setting": "not-read", "prior": "refused"}, None),
        ({"prior": "retry"}, None),
    ],
)
def test_one_open_claim_per_lane_residual_the_plan_states_the_receipt_reason(
    values: dict[str, Any], expected: str | None
) -> None:
    assert plan([row(0)], **values).get("stated_reason", "missing") == expected


def test_one_open_claim_per_lane_residual_an_unasked_request_states_no_reason() -> None:
    assert plan([row(0, "STATUS")], "unread").get("stated_reason", "missing") is None


def _planner(*answers: tuple[str, str, int] | tuple[str, str, int, str]) -> Any:
    """A planner that gives these (action, reason, check count[, stated_reason]) in turn."""
    left = list(answers)

    class Fake:
        def handle(self, request: Any) -> Any:
            action, reason, count, *stated = left.pop(0)
            values: dict[str, Any] = {
                "action": EnumLanePlanAction(action),
                "reason": EnumLaneReason(reason),
                "checks": tuple(
                    {
                        "row_id": r.row_id,
                        "lane": r.lane,
                        "asked_run": r.run,
                        "earlier_row_ids": (),
                    }
                    for r in request.rows[:count]
                ),
            }
            values["stated_reason"] = EnumLaneReason(stated[0]) if stated else None
            return ModelLaneOpenClaimPlanComputeResult(
                plan_lane_checks=ModelLanePlan(**values)
            )

    return Fake()


def _completion(action: str, reason: str) -> Any:
    class Fake:
        def handle(self, request: Any) -> Any:
            return ModelLaneOpenClaimCompletionComputeResult(
                complete_lane_admission=ModelLaneCompletion(
                    action=EnumLaneAction(action),
                    reason=EnumLaneReason(reason),
                    lane="",
                    open_count=0,
                    claims=(),
                )
            )

    return Fake()


def _fake(
    handler: Any, monkeypatch: pytest.MonkeyPatch, key: type[Any], service: Any
) -> None:
    real = handler._lane_open_service
    monkeypatch.setattr(
        handler,
        "_lane_open_service",
        lambda wanted: service if wanted is key else real(wanted),
    )


@pytest.mark.parametrize(
    ("reason", "stated", "expected"),
    [
        ("rule-off", "not-judged-here", "not-judged-here"),
        ("setting-unread", None, ""),
        ("not-judged-here", "rule-off", "rule-off"),
    ],
)
def test_one_open_claim_per_lane_residual_the_receipt_follows_the_stated_reason(
    monkeypatch: pytest.MonkeyPatch, reason: str, stated: str | None, expected: str
) -> None:
    handler, _ = _memory_serve()
    apply_setting(handler, "refuse")
    answer: tuple[Any, ...] = ("bypass", reason, 0)
    _fake(
        handler,
        monkeypatch,
        ProtocolLaneOpenClaimPlan,
        _planner(answer if stated is None else (*answer, stated)),
    )
    got = _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    assert (got.status, got.message) == ("accepted", expected)


# --- R5: one typed error for a record that cannot be read ----------------------------------------


def _bad_record_row(lane: str) -> str:
    return claim_row(lane, "rlane-bad", "2026-02-30T10:00:00Z")


def _memory_with(*rows: str) -> InMemoryBusLedgerStore:
    store = InMemoryBusLedgerStore()
    for text in rows:
        store.append(uuid4(), 1, text.replace("{req}", str(uuid4())))
    return store


def test_one_open_claim_per_lane_residual_memory_names_an_impossible_date() -> None:
    lane = new_lane()
    store = _memory_with(_bad_record_row(lane))
    with pytest.raises(ValueError, match=r".*") as caught:
        store.lane_history((lane,))
    assert isinstance(caught.value, _record_error()), "not the typed record error"
    assert type(caught.value.__cause__) is ValueError


def test_one_open_claim_per_lane_residual_database_names_a_malformed_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PostgresLedgerStore(
        "postgresql://unused@localhost/unused",
        latest_row_types=frozenset(),
        window_hours=1,
    )
    monkeypatch.setattr(
        store,
        "_read",
        lambda *_args: [{"text": None, "ledger_seq": 1, "db_time": "never"}],
    )
    with pytest.raises(ValueError, match=r".*") as caught:
        store.lane_history(("a",))
    assert isinstance(caught.value, _record_error()), "not the typed record error"
    assert type(caught.value.__cause__).__name__ == "ValidationError"


def test_one_open_claim_per_lane_residual_a_read_fault_is_not_a_record_fault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PostgresLedgerStore(
        "postgresql://unused@localhost/unused",
        latest_row_types=frozenset(),
        window_hours=1,
    )

    def broken(*args: object) -> Any:
        raise ValueError("the read itself")

    monkeypatch.setattr(store, "_read", broken)
    with pytest.raises(ValueError, match="the read itself") as caught:
        store.lane_history(("a",))
    assert type(caught.value) is ValueError
    memory = InMemoryBusLedgerStore()
    monkeypatch.setattr(memory, "_numbered_blocks", broken)
    with pytest.raises(ValueError, match="the read itself") as caught:
        memory.lane_history(("a",))
    assert type(caught.value) is ValueError


def _serve_with_read(
    monkeypatch: pytest.MonkeyPatch, read: Callable[[str, Any], Any]
) -> tuple[Any, InMemoryBusLedgerStore]:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    replace_history_reads(monkeypatch, store, read)
    return handler, store


def _raising(*errors: BaseException) -> Callable[[str, Any], Any]:
    left = list(errors)

    def read(lane: str, original: Any) -> Any:
        if left:
            raise left.pop(0)
        return original()

    return read


def test_one_open_claim_per_lane_residual_an_unrelated_value_error_goes_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _serve_with_read(monkeypatch, _raising(ValueError("unrelated")))
    with pytest.raises(ValueError, match="unrelated"):
        _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    assert store.text() == ""


def test_one_open_claim_per_lane_residual_a_record_fault_refuses_as_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _serve_with_read(monkeypatch, _raising(_record_error()("bad")))
    answer = _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    assert answer.status == "refused", (answer.status, answer.message)
    assert "lane-open-unread" in answer.message
    assert store.text() == ""


def test_one_open_claim_per_lane_residual_a_lost_connection_still_runs_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _ = _serve_with_read(
        monkeypatch, _raising(LedgerStoreConnectionLostError("dropped"))
    )
    _accepted(_send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0))))


def test_one_open_claim_per_lane_residual_a_good_then_a_bad_fact_gives_no_partial_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "off")
    lane = new_lane()
    _accepted(_send(handler, claim_row(lane, "rlane-a-1", _stamp(0))))
    _accepted(_send(handler, _bad_record_row(lane)))
    apply_setting(handler, "refuse")
    seen: list[Any] = []
    real = handler._lane_open_service(ProtocolLaneOpenClaimHistory)

    class Spy:
        def handle(self, request: Any) -> Any:
            seen.append((request.read.value, request.stored))
            return real.handle(request)

    _fake(handler, monkeypatch, ProtocolLaneOpenClaimHistory, Spy())
    before = store.text()
    answer = _send(handler, claim_row(lane, "rlane-a-2", _stamp(1)))
    assert "lane-open-unread" in answer.message, answer.message
    assert seen == [("failed", ())]
    assert store.text() == before


class _OtherError(Exception):
    pass


def _caused(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("make", "name"),
    [
        (lambda typed: _caused(typed("x"), KeyError("k")), "KeyError"),
        (lambda typed: _caused(typed("x"), ValueError("v")), "ValueError"),
        (lambda _typed: ValueError("plain"), "ValueError"),
        (lambda _typed: _caused(_OtherError("o"), KeyError("k")), "_OtherError"),
        (
            lambda _typed: LedgerStoreUnavailableError("down"),
            "LedgerStoreUnavailableError",
        ),
    ],
    ids=["typed_key", "typed_value", "plain", "other_with_cause", "unavailable"],
)
def test_one_open_claim_per_lane_residual_the_recipient_note_keeps_its_text(
    monkeypatch: pytest.MonkeyPatch,
    make: Callable[[type[ValueError]], BaseException],
    name: str,
) -> None:
    handler, _ = _serve_with_read(monkeypatch, _raising(make(_record_error())))
    answer = _send(handler, _message_row("some-lane"))
    assert (answer.status, answer.message) == (
        "accepted",
        f"recipient check did not run ({name})",
    )


def test_one_open_claim_per_lane_residual_a_repeat_keeps_its_answer_over_a_bad_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    request_id = uuid4()

    def send() -> Any:
        return handler.handle(
            ModelWorkLedgerAppendRequest(
                request_id=request_id,
                rows=_message_row("some-lane").replace("{req}", str(request_id)),
                requested_by_lane="lane",
                requesting_host="lab-host",
                requested_at=datetime.now(UTC),
            ),
            writer_principal="developer",
        )

    _accepted(send())
    replace_history_reads(monkeypatch, store, _raising(_record_error()("bad")))
    try:
        status = send().status
    except ValueError as error:
        status = f"raised {type(error).__name__}"
    assert status == "duplicate", "a repeated request must keep its first answer"


# --- R6: what the step does with each answer -----------------------------------------------------


@pytest.mark.parametrize(
    "answers",
    [
        [("check", "none", 0)],
        [("retry", "prior-retry", 0)],
        [("read-setting", "none", 0), ("read-setting", "none", 0)],
        [("refuse", "prior-refusal", 0)],
        [("bypass", "open-claim", 0)],
        [("check", "rule-off", 1)],
        [("refuse", "none", 0)],
    ],
    ids=[
        "empty_check",
        "retry",
        "setting_twice",
        "refusal_without_one",
        "bypass_other_reason",
        "check_other_reason",
        "refuse_other_reason",
    ],
)
def test_one_open_claim_per_lane_residual_a_plan_with_no_line_fails(
    monkeypatch: pytest.MonkeyPatch, answers: list[tuple[str, str, int]]
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    _fake(handler, monkeypatch, ProtocolLaneOpenClaimPlan, _planner(*answers))
    reads: list[str] = []
    replace_history_reads(
        monkeypatch, store, lambda lane, original: reads.append(lane) or original()
    )
    with pytest.raises(RuntimeError, match="lane-open: no line for") as caught:
        _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    assert not isinstance(caught.value, LedgerStoreUnavailableError)
    assert (store.text(), reads) == ("", [])


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ("retry", "store-unavailable"),
        ("read-next", "none"),
        ("refuse", "none"),
        ("refuse", "rule-off"),
        ("accept", "open-claim"),
    ],
)
def test_one_open_claim_per_lane_residual_a_completion_with_no_line_fails(
    monkeypatch: pytest.MonkeyPatch, action: str, reason: str
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    _fake(
        handler,
        monkeypatch,
        ProtocolLaneOpenClaimCompletion,
        _completion(action, reason),
    )
    with pytest.raises(RuntimeError, match="lane-open: no line for") as caught:
        _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    assert not isinstance(caught.value, LedgerStoreUnavailableError)
    assert store.text() == ""


def test_one_open_claim_per_lane_residual_the_kept_error_is_the_one_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    first, later = new_lane(), new_lane()
    down = LedgerStoreUnavailableError("second read is down")
    replace_history_reads(
        monkeypatch,
        store,
        lambda lane, original: (
            original() if lane == first else (_ for _ in ()).throw(down)
        ),
    )
    outcomes: list[list[str]] = []
    real = handler._lane_open_service(ProtocolLaneOpenClaimCompletion)

    class Spy:
        def handle(self, request: Any) -> Any:
            outcomes.append([o.state.value for o in request.outcomes])
            return real.handle(request)

    _fake(handler, monkeypatch, ProtocolLaneOpenClaimCompletion, Spy())
    seen: list[BaseException] = []
    original = handler._judge_lanes

    def judge(*args: Any) -> Any:
        try:
            return original(*args)
        except BaseException as exc:
            seen.append(exc)
            raise

    monkeypatch.setattr(handler, "_judge_lanes", judge)
    answer = _send(
        handler,
        claim_row(first, "rlane-a-1", _stamp(0)),
        claim_row(later, "rlane-b-1", _stamp(0)),
    )
    assert answer.status == "retry", (answer.status, answer.message)
    assert seen, "nothing was raised from the judging"
    assert seen[0] is down
    assert outcomes == [["ready"], ["ready", "unavailable"]]
    assert store.text() == ""


# --- R6: the adapter's carrying, recorded as one ordered list ------------------------------------


def _ledger_row(
    row_id: int, row_type: str, lane: str, run: str, minute: int
) -> dict[str, Any]:
    claim = row_type == "CLAIM"
    return {
        "row_id": row_id,
        "row_type": row_type,
        "lane": lane,
        "stamp": _stamp(minute),
        "run": run,
        "actor": "script:onex-remote-lane" if claim else "agent:remote-lane",
        "host": "h1" if claim else "",
        "parent_ticket": "",
    }


def _record(
    handler: Any, store: Any, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, Any]]:
    """Record every history read and every request each decision gets, in order."""
    events: list[tuple[str, Any]] = []
    real = handler._lane_open_service
    names = {
        ProtocolLaneOpenClaimPlan: "plan",
        ProtocolLaneOpenClaimHistory: "prepare",
        LANE_OPEN_CLAIM_PROTOCOL: "admit",
        ProtocolLaneOpenClaimCompletion: "complete",
    }

    def service(key: type[Any]) -> Any:
        found = real(key)

        class Recording:
            def handle(self, request: Any) -> Any:
                asked = request.model_dump(mode="json")
                if names[key] == "prepare":
                    asked["stored"] = [
                        (item["fact"]["ledger_seq"], item["row"]["row_id"])
                        for item in asked["stored"]
                    ]
                events.append((names[key], asked))
                return found.handle(request)

        return Recording()

    monkeypatch.setattr(handler, "_lane_open_service", service)
    history = store.lane_history

    def read(lanes: Any) -> Any:
        events.append(("read", tuple(lanes)))
        return history(lanes)

    monkeypatch.setattr(store, "lane_history", read)
    return events


def _admit_row(
    position: int, kind: str, minute: int, run: str, closed: int | None = None
) -> dict[str, Any]:
    return {
        "position": position,
        "kind": kind,
        "stamp": _stamp(minute),
        "run": run,
        "is_runner": kind == "claim",
        "is_child": False,
        "closed_position": closed,
    }


def _plan_event(rows: list[dict[str, Any]], setting: str) -> tuple[str, Any]:
    return (
        "plan",
        {"rows": rows, "setting": setting, "storage": "database", "prior": "none"},
    )


def _prepare_event(
    lane: str,
    run: str,
    stored: list[tuple[int | None, int]],
    earlier: list[dict[str, Any]],
    resolved: list[dict[str, Any]],
) -> tuple[str, Any]:
    return (
        "prepare",
        {
            "stored": stored,
            "earlier": earlier,
            "lane": lane,
            "asked_run": run,
            "read": "read",
            "resolved": resolved,
        },
    )


def _resolved(ids: list[int], *closes: tuple[int, int | None]) -> dict[str, Any]:
    return {
        "row_ids": ids,
        "closes": [{"closing_row_id": c, "claim_row_id": o} for c, o in closes],
    }


def _facts(run: str, rows: list[dict[str, Any]]) -> tuple[str, Any]:
    return ("admit", {"facts": {"rows": rows, "asked_run": run, "history_read": True}})


def _answer(*open_positions: tuple[str, int]) -> dict[str, Any]:
    return {
        "verdict": "refuse" if open_positions else "accept",
        "outstanding_runs": [run for run, _ in open_positions],
        "outstanding_positions": [position for _, position in open_positions],
    }


def _outcome_event(
    lane: str, run: str, orders: list[list[int]], answers: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "lane": lane,
        "asked_run": run,
        "state": "ready",
        "orders": [{"row_ids": ids} for ids in orders],
        "answers": answers,
    }


def _complete_event(
    planned: int, outcomes: list[dict[str, Any]], rows: list[dict[str, Any]]
) -> tuple[str, Any]:
    return ("complete", {"planned": planned, "outcomes": outcomes, "rows": rows})


def test_one_open_claim_per_lane_residual_one_claim_is_carried_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "off")
    _accepted(_send(handler, claim_row("a", "r1", _stamp(0))))
    _accepted(_send(handler, terminal_row("a", "r1", _stamp(1), _stamp(0))))
    apply_setting(handler, "refuse")
    events = _record(handler, store, monkeypatch)
    _accepted(_send(handler, claim_row("a", "r2", _stamp(2))))
    asked = _ledger_row(0, "CLAIM", "a", "r2", 2)
    old = _ledger_row(1, "CLAIM", "a", "r1", 0)
    end = _ledger_row(2, "TERMINAL", "a", "r1", 1)
    assert events == [
        _plan_event([asked], "not-read"),
        _plan_event([asked], "refuse"),
        ("read", ("a",)),
        _prepare_event("a", "r2", [(1, 1), (2, 2)], [], []),
        _prepare_event("a", "r2", [(1, 1), (2, 2)], [], [_resolved([1, 2], (2, 1))]),
        _facts(
            "r2",
            [_admit_row(1, "claim", 0, "r1"), _admit_row(2, "closing", 1, "r1", 1)],
        ),
        _complete_event(
            1, [_outcome_event("a", "r2", [[1, 2]], [_answer()])], [asked, old, end]
        ),
    ]


def test_one_open_claim_per_lane_residual_two_claims_are_carried_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    events = _record(handler, store, monkeypatch)
    _accepted(
        _send(
            handler,
            claim_row("a", "r1", _stamp(0)),
            claim_row("b", "r2", _stamp(0)),
        )
    )
    first = _ledger_row(0, "CLAIM", "a", "r1", 0)
    second = _ledger_row(1, "CLAIM", "b", "r2", 0)
    one = _outcome_event("a", "r1", [[]], [_answer()])
    two = _outcome_event("b", "r2", [[]], [_answer()])
    assert events == [
        _plan_event([first, second], "not-read"),
        _plan_event([first, second], "refuse"),
        ("read", ("a",)),
        _prepare_event("a", "r1", [], [], []),
        _prepare_event("a", "r1", [], [], [_resolved([])]),
        _facts("r1", []),
        _complete_event(2, [one], [first, second]),
        ("read", ("b",)),
        _prepare_event("b", "r2", [], [first], []),
        _prepare_event("b", "r2", [], [first], [_resolved([])]),
        _facts("r2", []),
        _complete_event(2, [one, two], [first, second]),
    ]


def test_one_open_claim_per_lane_residual_a_refusal_stops_the_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "off")
    _accepted(_send(handler, claim_row("a", "r0", _stamp(0))))
    apply_setting(handler, "refuse")
    events = _record(handler, store, monkeypatch)
    answer = _send(
        handler, claim_row("a", "r1", _stamp(1)), claim_row("b", "r2", _stamp(1))
    )
    assert answer.status == "refused", (answer.status, answer.message)
    assert [name for name, _ in events] == [
        "plan",
        "plan",
        "read",
        "prepare",
        "prepare",
        "admit",
        "complete",
    ]


def test_one_open_claim_per_lane_residual_tied_orders_are_carried_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    at = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    tied = tuple(
        ModelLaneHistoryFact(
            text=claim_row("a", run, _stamp(0)).replace("{req}", str(uuid4())),
            ledger_seq=None,
            db_time=at,
        )
        for run in ("r1", "r2")
    )
    monkeypatch.setattr(store, "lane_history", lambda _lanes: tied)
    events = _record(handler, store, monkeypatch)
    answer = _send(handler, claim_row("a", "r3", _stamp(1)))
    assert answer.status == "refused", (answer.status, answer.message)
    asked = _ledger_row(0, "CLAIM", "a", "r3", 1)
    one = _ledger_row(1, "CLAIM", "a", "r1", 0)
    two = _ledger_row(2, "CLAIM", "a", "r2", 0)
    stored = [(None, 1), (None, 2)]
    orders = [[1, 2], [2, 1]]
    assert events == [
        _plan_event([asked], "not-read"),
        _plan_event([asked], "refuse"),
        ("read", ("a",)),
        _prepare_event("a", "r3", stored, [], []),
        _prepare_event("a", "r3", stored, [], [_resolved(o) for o in orders]),
        _facts(
            "r3", [_admit_row(1, "claim", 0, "r1"), _admit_row(2, "claim", 0, "r2")]
        ),
        _facts(
            "r3", [_admit_row(1, "claim", 0, "r2"), _admit_row(2, "claim", 0, "r1")]
        ),
        _complete_event(
            1,
            [
                _outcome_event(
                    "a",
                    "r3",
                    orders,
                    [_answer(("r1", 1), ("r2", 2)), _answer(("r2", 1), ("r1", 2))],
                )
            ],
            [asked, one, two],
        ),
    ]


# --- R6: who catches a wrong body ----------------------------------------------------------------


def test_one_open_claim_per_lane_residual_body_plan_asks_then_checks() -> None:
    rows = [row(0, lane="a", run="r1"), row(1, lane="b", run="r2")]
    asked = plan(rows, "not-read")
    assert (asked["action"], asked["checks"]) == ("read-setting", [])
    checked = plan(rows, "refuse")
    assert checked["action"] == "check"
    assert [
        (c["row_id"], c["lane"], c["asked_run"], c["earlier_row_ids"])
        for c in checked["checks"]
    ] == [(0, "a", "r1", []), (1, "b", "r2", [0])], "a check is dropped or repeated"


def test_one_open_claim_per_lane_residual_body_plan_never_checks_over_a_refusal_or_a_file() -> (
    None
):
    assert plan([row(0)], "refuse", prior="refused")["action"] == "refuse"
    assert plan([row(0)], "refuse", storage="file")["action"] == "bypass"
    assert plan([row(0)], "refuse")["action"] == "check", "a check is due"


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ([("refuse", (1,))], ("refuse", "open-claim")),
        ([("accept", ()), ("refuse", (1,))], ("refuse", "history-unread")),
    ],
    ids=["a_refusing_first", "mixed_over_tied_orders"],
)
def test_one_open_claim_per_lane_residual_body_completion_keeps_a_refusal(
    first: list[tuple[str, tuple[int, ...]]], expected: tuple[str, str]
) -> None:
    for planned, rest in ((2, []), (1, [])):
        got = complete([outcome(answers=first), *rest], planned)
        assert (got["action"], got["reason"]) == expected, "a refusal was passed over"


@pytest.mark.parametrize(
    ("state", "expected"),
    [("unavailable", "retry"), ("unread", "refuse"), ("resolve", "refuse")],
)
def test_one_open_claim_per_lane_residual_body_completion_never_accepts_a_fault(
    state: str, expected: str
) -> None:
    got = complete([outcome(), outcome(state, (), lane="b")], 2)
    assert got["action"] == expected, "the full count was accepted over a fault"


def test_one_open_claim_per_lane_residual_body_completion_waits_for_every_check() -> (
    None
):
    got = complete([outcome()], 2)
    assert got["action"] == "read-next", "accepted before the second check was read"
