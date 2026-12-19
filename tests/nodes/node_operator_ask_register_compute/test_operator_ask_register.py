# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27725: the operator ask register, one action per person-held row."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_operator_ask_register_compute.handlers.handler_operator_ask_register import (
    HandlerOperatorAskRegister,
)
from omnimarket.nodes.node_operator_ask_register_compute.models.model_operator_ask_register import (
    ModelOperatorAskRegisterRequest,
    ModelOperatorAskRegisterResult,
)

NOW = "2026-12-16T22:54:00Z"


def _row(row_id: str, **over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "row_id": row_id,
        "kind": "person-held",
        "subject": f"subject of {row_id}",
        "ticket": f"T-{row_id}",
        "step": "operator",
        "command": f"do-{row_id} --now",
    }
    base.update(over)
    return base


def _run(
    rows: list[dict[str, object]],
    ledger: list[dict[str, object]] | None = None,
    now: str = NOW,
) -> ModelOperatorAskRegisterResult:
    request = ModelOperatorAskRegisterRequest.model_validate(
        {"now": now, "rows": rows, "ledger": ledger or []}
    )
    return HandlerOperatorAskRegister().handle(request)


def _ask_row(ts: str, ask_id: str = "ask-1", row_id: str = "A1") -> dict[str, object]:
    return {
        "ts": ts,
        "type": "MSG",
        "id": ask_id,
        "to": "operator",
        "row_id": row_id,
        "question": "q?",
    }


def test_operator_ask_first_ask_is_dated() -> None:
    result = _run([_row("A1")])
    assert len(result.actions) == 1
    action = result.actions[0]
    assert action.action == "ASK"
    assert action.row_id == "A1"
    assert action.addressee == "operator"
    assert action.question.endswith("?")
    assert "A1" in action.question
    assert action.command == "do-A1 --now"
    assert action.asked_at == NOW
    assert action.due_at == "2026-12-17T22:54:00Z"


def test_operator_ask_reask_interval() -> None:
    ledger = [_ask_row("2026-12-16T10:00:00Z")]
    before = _run([_row("A1", last_ask_id="ask-1")], ledger, "2026-12-17T09:59:59Z")
    assert before.actions[0].action == "WAITING"
    at_due = _run([_row("A1", last_ask_id="ask-1")], ledger, "2026-12-17T10:00:00Z")
    action = at_due.actions[0]
    assert action.action == "RE_ASK"
    assert action.age_seconds == 24 * 3600
    assert action.due_at == "2026-12-18T10:00:00Z"
    # the re-ask is recorded by the caller as the row's new last ask: no second one in the window
    ledger.append(_ask_row("2026-12-17T10:00:00Z", "ask-2"))
    again = _run([_row("A1", last_ask_id="ask-2")], ledger, "2026-12-17T20:00:00Z")
    assert again.actions[0].action == "WAITING"


def test_operator_ask_answer_closes_or_derives() -> None:
    ask = _ask_row("2026-12-16T10:00:00Z")
    for answer in (
        {"ts": "2026-12-16T11:00:00Z", "type": "ACK", "re": "ask-1"},
        {"ts": "2026-12-16T11:00:00Z", "type": "RULING", "ticket": "T-A1"},
        {"ts": "2026-12-16T11:00:00Z", "type": "OPERATOR-CONSENT", "ticket": "T-A1"},
    ):
        closed = _run([_row("A1", last_ask_id="ask-1")], [ask, answer])
        assert [a.action for a in closed.actions] == ["CLOSE"]
    standing = {"ts": "2026-11-20T11:37:47Z", "type": "RULING", "ticket": "T-A1"}
    derived = _run([_row("A1", last_ask_id="ask-1")], [ask, standing])
    assert derived.actions[0].action == "DERIVED"
    assert derived.actions[0].cites == "2026-11-20T11:37:47Z"
    no_ask = _run([_row("A1")], [standing])
    assert [a.action for a in no_ask.actions] == ["DERIVED"]
    other = {"ts": "2026-12-16T11:00:00Z", "type": "RULING", "ticket": "T-other"}
    assert (
        _run([_row("A1", last_ask_id="ask-1")], [ask, other]).actions[0].action
        == "WAITING"
    )


def test_operator_ask_routes_non_operator_rows() -> None:
    rows = [
        _row("C1", step="collaborator", owner="the collaborator"),
        _row("C2", step="cloud_owner", owner="the cloud owner"),
        _row("W1", step="ticketing_write"),
        _row("W2", step="lab_doable"),
    ]
    actions = _run(rows).actions
    assert [a.action for a in actions] == [
        "ROUTE_OTHER",
        "ROUTE_OTHER",
        "WORKER",
        "WORKER",
    ]
    assert [a.addressee for a in actions[:2]] == ["the collaborator", "the cloud owner"]
    assert all(a.addressee != "operator" for a in actions)
    with pytest.raises(ValueError, match="owner other than the operator"):
        _run([_row("C3", step="collaborator", owner="operator")])


def test_recorded_thirteen_person_held_rows() -> None:
    """The 22:54Z state of the thirteen rows (ledger cells as recorded; row tickets are fixture ids)."""
    operator_rows = ["A28", "A80", "A94", "A116", "A168", "A169", "A225"]
    rows = [_row(r) for r in operator_rows]
    rows += [
        _row("A76"),
        _row("A177"),
        _row("A182", step_done=True),
        _row("A79", step="collaborator", owner="the collaborator"),
        _row("A8", step="ticketing_write"),
        _row("A154", step="lab_doable"),
    ]
    ledger = [
        {
            "ts": "2026-12-09T14:13:58Z",
            "type": "RULING",
            "ticket": "T-A76",
            "parks": True,
            "text": "discord channel can wait.",
        },
        {"ts": "2026-11-20T11:37:47Z", "type": "RULING", "ticket": "T-A177"},
    ]
    result = _run(rows, ledger)
    got = {a.row_id: a for a in result.actions}
    assert len(result.actions) == 13
    assert {r: got[r].action for r in operator_rows} == dict.fromkeys(
        operator_rows, "ASK"
    )
    assert got["A76"].action == "PARKED"
    assert got["A76"].cites == "2026-12-09T14:13:58Z"
    assert "discord channel can wait." in got["A76"].detail
    assert got["A177"].action == "DERIVED"
    assert got["A177"].cites == "2026-11-20T11:37:47Z"
    assert got["A182"].action == "CLOSE"
    assert got["A79"].action == "ROUTE_OTHER"
    assert got["A8"].action == "WORKER"
    assert got["A154"].action == "WORKER"


def _writer_ask(ts: str, ticket: str, ask_id: str = "ask-w") -> dict[str, object]:
    """An ask as the ask writer builds it: MSG, id, to, ticket and question; no row cell."""
    return {
        "ts": ts,
        "type": "MSG",
        "id": ask_id,
        "to": "operator",
        "ticket": ticket,
        "question": "q?",
    }


def test_operator_ask_matches_ticket_bound_ask() -> None:
    ledger = [_writer_ask("2026-12-16T21:54:00Z", "T-A1")]
    result = _run([_row("A1")], ledger)
    assert result.actions[0].action == "WAITING"
    assert result.actions[0].asked_at == "2026-12-16T21:54:00Z"
    # an ask that names another row is not matched by ticket
    named = [{**_writer_ask("2026-12-16T21:54:00Z", "T-A1"), "row_id": "A2"}]
    assert _run([_row("A1")], named).actions[0].action == "ASK"
    # two rows on one ticket: the ticket does not pick one
    shared = _run(
        [_row("A1", ticket="T-X"), _row("A2", ticket="T-X")],
        [_writer_ask("2026-12-16T21:54:00Z", "T-X")],
    )
    assert [a.action for a in shared.actions] == ["ASK", "ASK"]
    # a row with no ticket never matches a ticket-only ask
    assert (
        _run([_row("A3", ticket="")], [_writer_ask("2026-12-16T21:54:00Z", "")])
        .actions[0]
        .action
        == "ASK"
    )


def test_operator_ask_answer_names_the_row() -> None:
    answer = {
        "ts": "2026-12-16T11:00:00Z",
        "type": "RULING",
        "ticket": "T-other",
        "rows": ["A116"],
    }
    ask = _ask_row("2026-12-16T10:00:00Z", row_id="A116")
    asked = _run([_row("A116", ticket="")], [ask, answer])
    assert asked.actions[0].action == "CLOSE"
    assert asked.actions[0].cites == "2026-12-16T11:00:00Z"
    unasked = _run([_row("A116", ticket="")], [answer])
    assert unasked.actions[0].action == "CLOSE"
    consent = {**answer, "type": "OPERATOR-CONSENT"}
    assert _run([_row("A116")], [ask, consent]).actions[0].action == "CLOSE"
    # an answer before the ask does not close the asked row; a row it does not name stays open
    early = {**answer, "ts": "2026-12-16T09:00:00Z"}
    assert (
        _run([_row("A116", ticket="")], [ask, early], "2026-12-16T10:30:00Z")
        .actions[0]
        .action
        == "WAITING"
    )
    assert _run([_row("A117", ticket="")], [answer]).actions[0].action == "ASK"


def test_recorded_answered_and_asked_rows() -> None:
    """Rows as recorded 2026-12-12 to 2026-12-18: the ask writer's row and the 2026-12-15T18:09:31Z RULING."""
    ledger = [
        _writer_ask("2026-12-18T09:00:00Z", "OMN-26887", "2026-12-18T09:00:00Z-ask"),
        {
            "ts": "2026-12-15T18:09:31Z",
            "type": "RULING",
            "ticket": "OMN-27016",
            "rows": ["A116"],
            "text": "customer workflow-file answer",
        },
    ]
    rows = [
        _row("A116", ticket=""),
        _row("A200", ticket="OMN-26887"),
        _row("A201", ticket="OMN-26999"),
    ]
    got = {a.row_id: a for a in _run(rows, ledger, "2026-12-18T10:00:00Z").actions}
    assert got["A116"].action == "CLOSE"
    assert got["A116"].cites == "2026-12-15T18:09:31Z"
    assert got["A200"].action == "WAITING"
    assert got["A201"].action == "ASK"


def test_operator_ask_action_carries_ledger_cells() -> None:
    first = _run([_row("A1")]).actions[0]
    again = _run(
        [_row("A1", last_ask_id="ask-1")],
        [_ask_row("2026-12-15T10:00:00Z")],
    ).actions[0]
    assert (first.action, again.action) == ("ASK", "RE_ASK")
    for action in (first, again):
        assert action.row_id == "A1"
        assert action.asked_at
        assert action.due_at
        assert action.ask_id
    # the cells a writer appends let the next read match the ask by row
    ledger = [
        {
            "ts": first.asked_at,
            "type": "MSG",
            "id": first.ask_id,
            "to": "operator",
            "row_id": first.row_id,
            "question": first.question,
        }
    ]
    assert _run([_row("A1")], ledger).actions[0].action == "WAITING"
