"""Refusals by value for each event, the intents, and the node's declared wiring."""

from __future__ import annotations

import inspect
import typing
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_placer_row_reducer.handlers.handler_placer_row_reducer import (
    HandlerPlacerRowReducer,
)
from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
    ModelPlacerRowDecision,
    ModelPlacerRowRequest,
)
from tests.nodes.node_placer_row_reducer.placer_row_builders import FACTS

NODE_DIR = Path(inspect.getfile(HandlerPlacerRowReducer)).parents[1]


def _at(minute: int) -> str:
    return f"2030-01-01T00:{minute:02d}:00Z"


def _text(number: int) -> dict[str, object]:
    return {"number": number, "digest": f"text-{number}"}


def _row(**change: object) -> dict[str, object]:
    row: dict[str, object] = {
        "line_key": "line-7",
        "phase": "leased",
        "holder": "placer-one",
        "lease_number": 3,
        "accepted": _text(1),
        "pending": None,
        "send_number": 0,
        "attempt": 1,
        "attempts_allowed": 2,
        "assignment": None,
        "consumed": False,
        "start_seen": None,
        "hold": None,
    }
    return row | change


ASSIGNMENT: dict[str, object] = {
    "grant_id": "grant-5",
    "lease_number": 3,
    "attempt": 1,
    "revision": 1,
    "text_digest": "text-1",
    "send_number": 1,
    "assignment_digest": "digest-5",
}


def _marked(**change: object) -> dict[str, object]:
    return _row(send_number=1, assignment=dict(ASSIGNMENT)) | change


def _granted(**change: object) -> dict[str, object]:
    return _marked(consumed=True) | change


def _run(**change: object) -> dict[str, object]:
    run = ASSIGNMENT | {"line_key": "line-7"}
    return run | change


def _ev(kind: str, **fields: object) -> dict[str, object]:
    return {"kind": kind, "at": _at(9)} | fields


def _hold(reason: str, minute: int = 2) -> dict[str, object]:
    return {"first_held_at": _at(minute), "reason": reason}


SEEN: dict[str, object] = {"seen_at": _at(1), "provenance": "target_reading"}
OWN: dict[str, object] = {"holder": "placer-one", "lease_number": 3}


def _receipt(**change: object) -> dict[str, object]:
    fields: dict[str, object] = {
        **OWN,
        "provenance": "target_receipt",
        "lease": "live",
        "run": _run(),
        "outcome": "ok",
        "slot": "taken",
    }
    return _ev("receipt_read", **(fields | change))


def _decide(row: dict[str, object], event: dict[str, object]) -> dict[str, object]:
    request = ModelPlacerRowRequest.model_validate(
        {"row": row, "row_version": "version-a", "event": event}
    )
    decision = HandlerPlacerRowReducer().handle(request)
    return decision.model_dump(mode="json")


def _ask(holder: str = "placer-two", **change: object) -> dict[str, object]:
    fields: dict[str, object] = {"holder": holder, "lease": "ended", "slot": "free"}
    return _ev("lease_asked", **(fields | change))


def _review(**change: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "provenance": "target_receipt",
        "holder": "placer-two",
        "lease": "ended",
        "run": _run(),
        "outcome": "ok",
        "slot": "taken",
    }
    return _ev("review_lease_asked", **(fields | change))


def _consume(**change: object) -> dict[str, object]:
    fields: dict[str, object] = {"holder": "placer-one", "lease": "live", "run": _run()}
    return _ev("consume_asked", **(fields | change))


def _reported(kind: str, **change: object) -> dict[str, object]:
    fields: dict[str, object] = {"provenance": "target_reading", "run": _run()}
    return _ev(kind, **(fields | change))


def _audit(**change: object) -> dict[str, object]:
    fields: dict[str, object] = {"slot": "taken", "no_process": True}
    return _reported("audited_exit", **(fields | change))


def _verdict(verdict: str, **change: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "verdict": verdict,
        "read_revision": 1,
        "read_send_number": 0,
    }
    return _ev("verdict", **(fields | change))


def _derived(source: int, number: int) -> dict[str, object]:
    return _ev("text_derived", source_number=source, text=_text(number))


# name: row, event, reason. Every one is refused or changes nothing.
REFUSALS: dict[str, tuple[dict[str, object], dict[str, object], str]] = {
    "lease_on_done_line": (_row(phase="done"), _ask(), "wrong_phase"),
    "lease_on_consumed_unrevoked": (_granted(), _ask(), "undecided"),
    "lease_taken_slot_not_seen": (_granted(), _ask(slot="taken"), "undecided"),
    "lease_on_review_line": (_row(phase="in_review"), _ask(), "wrong_phase"),
    "review_lease_leased_line": (_granted(), _review(), "wrong_phase"),
    "review_lease_while_live": (
        _granted(phase="in_review"),
        _review(lease="live"),
        "lease_held",
    ),
    "review_lease_unmarked": (_row(phase="in_review"), _review(), "no_mark"),
    "review_lease_no_grant": (_marked(phase="in_review"), _review(), "no_grant"),
    "review_lease_old_send": (
        _granted(phase="in_review"),
        _review(run=_run(send_number=2)),
        "stale",
    ),
    "review_lease_other_line": (
        _granted(phase="in_review"),
        _review(run=_run(line_key="line-8")),
        "wrong_identity",
    ),
    "review_lease_ok_slot_revoked": (
        _granted(phase="in_review"),
        _review(slot="revoked"),
        "no_evidence",
    ),
    "review_lease_refused_slot_taken": (
        _granted(phase="in_review"),
        _review(outcome="refused"),
        "no_evidence",
    ),
    "renew_on_open_line": (
        _row(phase="open"),
        _ev("lease_renewed", **OWN),
        "wrong_phase",
    ),
    "renew_other_holder": (
        _row(),
        _ev("lease_renewed", holder="placer-two", lease_number=3),
        "wrong_identity",
    ),
    "lapse_old_lease": (
        _granted(),
        _ev("lease_lapsed", holder="placer-two", lease_number=2),
        "stale",
    ),
    "lapse_other_holder": (
        _granted(),
        _ev("lease_lapsed", holder="placer-two", lease_number=3),
        "wrong_identity",
    ),
    "lapse_done_line": (
        _granted(phase="done"),
        _ev("lease_lapsed", **OWN),
        "no_change",
    ),
    "lapse_already_held": (
        _granted(hold=_hold("read_absent")),
        _ev("lease_lapsed", **OWN),
        "no_change",
    ),
    "mark_on_review_line": (
        _row(phase="in_review"),
        _ev(
            "marked",
            **OWN,
            grant_id="grant-6",
            assignment_digest="digest-6",
            facts=FACTS,
        ),
        "wrong_phase",
    ),
    "mark_with_old_lease": (
        _row(),
        _ev(
            "marked",
            holder="placer-one",
            lease_number=2,
            grant_id="grant-6",
            assignment_digest="digest-6",
            facts=FACTS,
        ),
        "stale",
    ),
    "consume_on_review_line": (
        _marked(phase="in_review"),
        _consume(),
        "wrong_phase",
    ),
    "consume_unmarked": (_row(), _consume(), "no_mark"),
    "consume_twice": (_granted(), _consume(), "already_consumed"),
    "consume_other_holder": (
        _marked(),
        _consume(holder="placer-two"),
        "wrong_identity",
    ),
    "consume_other_digest": (
        _marked(),
        _consume(run=_run(assignment_digest="digest-9")),
        "wrong_identity",
    ),
    "consume_after_new_text": (
        _marked(accepted=_text(2)),
        _consume(),
        "stale",
    ),
    "consume_after_takeover": (_marked(lease_number=4), _consume(), "stale"),
    "consume_changed_text_digest": (
        _marked(accepted={"number": 1, "digest": "text-9"}),
        _consume(),
        "wrong_identity",
    ),
    "hand_back_open_line": (
        _row(phase="open"),
        _ev("handed_back", **OWN),
        "wrong_phase",
    ),
    "hand_back_other_holder": (
        _row(),
        _ev("handed_back", holder="placer-two", lease_number=3),
        "wrong_identity",
    ),
    "release_unmarked": (
        _row(),
        _ev("release_asked", **OWN, slot="free"),
        "no_mark",
    ),
    "release_consumed_free_slot": (
        _granted(lease_number=4),
        _ev("release_asked", holder="placer-one", lease_number=4, slot="free"),
        "undecided",
    ),
    "reset_leased_line": (
        _marked(),
        _ev("reset_asked", slot="revoked"),
        "wrong_phase",
    ),
    "reset_unmarked": (
        _row(phase="in_review"),
        _ev("reset_asked", slot="revoked"),
        "no_mark",
    ),
    "absent_on_open_line": (
        _marked(phase="open"),
        _ev("read_absent", provenance="target_reading", **OWN),
        "wrong_phase",
    ),
    "absent_unmarked": (
        _row(),
        _ev("read_absent", provenance="target_reading", **OWN),
        "no_mark",
    ),
    "seen_from_placement": (
        _granted(),
        _reported("seen_running", provenance="placement_verdict"),
        "no_evidence",
    ),
    "seen_on_done_line": (
        _granted(phase="done"),
        _reported("seen_running"),
        "wrong_phase",
    ),
    "seen_again": (_granted(start_seen=SEEN), _reported("seen_running"), "no_change"),
    "receipt_from_reading": (
        _granted(),
        _receipt(provenance="target_reading"),
        "no_evidence",
    ),
    "receipt_old_attempt": (_granted(), _receipt(run=_run(attempt=2)), "stale"),
    "receipt_after_lease_end": (_granted(), _receipt(lease="ended"), "lease_ended"),
    "receipt_ok_slot_revoked": (_granted(), _receipt(slot="revoked"), "no_evidence"),
    "receipt_failed_slot_free": (
        _granted(),
        _receipt(outcome="failed", slot="free"),
        "no_evidence",
    ),
    "receipt_refused_slot_taken": (
        _granted(),
        _receipt(outcome="refused"),
        "no_evidence",
    ),
    "receipt_old_lease": (_granted(), _receipt(lease_number=2), "stale"),
    "receipt_on_done_line": (_granted(phase="done"), _receipt(), "wrong_phase"),
    "slot_revoked_from_wrapper": (
        _granted(),
        _reported("slot_revoked", provenance="wrapper_answer"),
        "no_evidence",
    ),
    "slot_revoked_no_grant": (_marked(), _reported("slot_revoked"), "no_grant"),
    "revoke_done_line": (
        _granted(phase="done"),
        _ev("revocation_due", cause="longest_age", lease="ended"),
        "wrong_phase",
    ),
    "revoke_without_grant": (
        _marked(),
        _ev("revocation_due", cause="successor", lease="ended"),
        "no_grant",
    ),
    "unreadable_hold_without_grant": (
        _marked(hold=_hold("read_absent")),
        _ev("target_unreadable"),
        "invalid_row",
    ),
    "unreadable_pending_not_newer": (
        _granted(pending=_text(1)),
        _ev("target_unreadable"),
        "invalid_row",
    ),
    "unreadable_attempt_over": (
        _row(attempt=3),
        _ev("target_unreadable"),
        "invalid_row",
    ),
    "unreadable_start_without_grant": (
        _marked(start_seen=SEEN),
        _ev("target_unreadable"),
        "invalid_row",
    ),
    "unreadable_send_mismatch": (
        _marked(send_number=2),
        _ev("target_unreadable"),
        "invalid_row",
    ),
    "unreadable_revision_mismatch": (
        _granted(accepted=_text(2)),
        _ev("target_unreadable"),
        "invalid_row",
    ),
    "unreadable_negative_lease": (
        _row(lease_number=-1),
        _ev("target_unreadable"),
        "invalid_row",
    ),
    "text_on_done_line": (
        _row(phase="done"),
        _ev("text_accepted", text=_text(2)),
        "wrong_phase",
    ),
    "text_not_newer": (_row(), _ev("text_accepted", text=_text(1)), "stale"),
    "text_older_than_pending": (
        _granted(pending=_text(3)),
        _ev("text_accepted", text=_text(2)),
        "stale",
    ),
    "rejected_text_on_done_line": (
        _row(phase="done"),
        _ev("text_rejected", text=_text(2)),
        "no_change",
    ),
    "derived_on_done_line": (_row(phase="done"), _derived(1, 2), "wrong_phase"),
    "derived_not_newer": (_row(accepted=_text(2)), _derived(2, 2), "stale"),
    "derived_beside_pending_old_source": (
        _granted(pending=_text(3)),
        _derived(1, 4),
        "stale",
    ),
    "verdict_refuse_in_review": (
        _row(phase="in_review"),
        _verdict("refuse"),
        "wrong_phase",
    ),
    "verdict_reopen_leased": (_row(), _verdict("reopen"), "wrong_phase"),
    "verdict_on_marked_line": (
        _marked(),
        _verdict("withdraw", read_send_number=1),
        "already_marked",
    ),
    "verdict_old_reading": (_row(send_number=1), _verdict("refuse"), "stale"),
    "verdict_old_revision": (
        _row(accepted=_text(2)),
        _verdict("withdraw"),
        "stale",
    ),
    "verdict_replace_without_text": (_row(), _verdict("replace"), "invalid_event"),
    "verdict_replace_not_newer": (
        _row(),
        _verdict("replace", text=_text(1)),
        "stale",
    ),
    "audit_from_receipt": (
        _granted(),
        _audit(provenance="target_receipt"),
        "no_evidence",
    ),
    "audit_slot_free": (_granted(), _audit(slot="free"), "no_evidence"),
    "audit_done_line": (_granted(phase="done"), _audit(), "wrong_phase"),
    "wrapper_claims_from_receipt": (
        _granted(),
        _reported("wrapper_answered", provenance="target_receipt"),
        "no_evidence",
    ),
    "wrapper_on_unmarked_line": (
        _row(),
        _reported("wrapper_answered", provenance="wrapper_answer"),
        "no_evidence",
    ),
    "placement_claims_from_reading": (
        _granted(),
        _reported("placement_verdict"),
        "no_evidence",
    ),
    "placement_on_done_line": (
        _granted(phase="done"),
        _reported("placement_verdict", provenance="placement_verdict"),
        "no_evidence",
    ),
}


@pytest.mark.parametrize("name", list(REFUSALS))
def test_refused_events_leave_the_row(name: str) -> None:
    row, event, reason = REFUSALS[name]
    got = _decide(row, event)
    assert got["reason"] == reason
    assert got["row"] == row
    assert got["intents"] == []


# name: row, event, fields that change, intent kinds
CHANGES: dict[
    str,
    tuple[dict[str, object], dict[str, object], dict[str, object], tuple[str, ...]],
] = {
    "lease_after_revocation": (
        _granted(),
        _ask(slot="revoked"),
        {"holder": "placer-two", "lease_number": 4},
        ("write_row",),
    ),
    "lease_after_seen_start": (
        _granted(start_seen=SEEN),
        _ask(slot="taken"),
        {"holder": "placer-two", "lease_number": 4},
        ("write_row",),
    ),
    "audit_opens_waiting_text": (
        _granted(pending=_text(2)),
        _audit(),
        {
            "phase": "in_review",
            "holder": None,
            "assignment": None,
            "consumed": False,
            "accepted": _text(2),
            "pending": None,
        },
        ("write_row", "open_pending"),
    ),
    "old_receipt_opens_waiting_text": (
        _granted(pending=_text(2), phase="in_review", attempt=1),
        _receipt(outcome="failed"),
        {
            "phase": "open",
            "holder": None,
            "assignment": None,
            "consumed": False,
            "accepted": _text(2),
            "pending": None,
        },
        ("write_row", "open_pending"),
    ),
    "last_failure_holds": (
        _granted(
            attempt=2,
            assignment=ASSIGNMENT | {"attempt": 2},
        ),
        _receipt(outcome="failed", run=_run(attempt=2)),
        {"phase": "in_review", "hold": _hold("attempts_used", 9)},
        ("write_row", "name_held"),
    ),
    "last_failure_keeps_first_moment": (
        _granted(
            attempt=2,
            assignment=ASSIGNMENT | {"attempt": 2},
            hold=_hold("lease_lapsed"),
        ),
        _receipt(outcome="failed", run=_run(attempt=2)),
        {"phase": "in_review", "hold": _hold("attempts_used")},
        ("write_row", "name_held"),
    ),
    "refused_receipt_drops_mark": (
        _granted(start_seen=SEEN),
        _receipt(outcome="refused", slot="revoked"),
        {"assignment": None, "consumed": False, "start_seen": None},
        ("write_row",),
    ),
    "ok_receipt_clears_hold": (
        _granted(phase="in_review", hold=_hold("read_absent")),
        _receipt(),
        {"phase": "done", "hold": None},
        ("write_row",),
    ),
    "absent_takes_over_lapse_moment": (
        _granted(hold=_hold("lease_lapsed")),
        _ev("read_absent", provenance="target_reading", **OWN),
        {"phase": "in_review", "hold": _hold("read_absent")},
        ("write_row", "name_held"),
    ),
    "absent_keeps_other_hold": (
        _granted(hold=_hold("attempts_used")),
        _ev("read_absent", provenance="target_reading", **OWN),
        {"phase": "in_review"},
        ("write_row",),
    ),
    "absent_unconsumed_has_no_hold": (
        _marked(),
        _ev("read_absent", provenance="target_reading", **OWN),
        {"phase": "in_review"},
        ("write_row",),
    ),
    "opened_text_takes_no_hold_or_start_along": (
        _granted(
            pending=_text(2),
            hold=_hold("read_absent"),
            start_seen=SEEN,
            attempt=2,
            assignment=ASSIGNMENT | {"attempt": 2},
        ),
        _audit(run=_run(attempt=2)),
        {
            "phase": "in_review",
            "holder": None,
            "assignment": None,
            "consumed": False,
            "start_seen": None,
            "hold": None,
            "accepted": _text(2),
            "pending": None,
            "attempt": 1,
        },
        ("write_row", "open_pending"),
    ),
    "second_waiting_text_replaces": (
        _granted(pending=_text(2)),
        _ev("text_accepted", text=_text(3)),
        {"pending": _text(3)},
        ("write_row",),
    ),
    "derived_waits_beside_grant": (
        _granted(),
        _derived(1, 2),
        {"pending": _text(2)},
        ("write_row",),
    ),
    "release_newer_text": (
        _marked(accepted=_text(2)),
        _ev("release_asked", **OWN, slot="free"),
        {"assignment": None},
        ("write_row",),
    ),
    "release_revoked_opens_text": (
        _granted(pending=_text(2), attempt=2, assignment=ASSIGNMENT | {"attempt": 2}),
        _ev("release_asked", **OWN, slot="revoked"),
        {
            "assignment": None,
            "consumed": False,
            "accepted": _text(2),
            "pending": None,
            "attempt": 1,
        },
        ("write_row", "open_pending"),
    ),
    "reset_without_holder_opens": (
        _marked(phase="in_review", holder=None),
        _ev("reset_asked", slot="free"),
        {"phase": "open", "assignment": None},
        ("write_row",),
    ),
    "replace_verdict": (
        _row(),
        _verdict("replace", text=_text(2)),
        {"accepted": _text(2)},
        ("write_row",),
    ),
    "refuse_verdict": (
        _row(),
        _verdict("refuse"),
        {"phase": "in_review"},
        ("write_row",),
    ),
    "reopen_verdict": (
        _row(phase="done"),
        _verdict("reopen"),
        {"phase": "open", "holder": None},
        ("write_row",),
    ),
    "withdraw_from_review": (
        _row(phase="in_review"),
        _verdict("withdraw"),
        {"phase": "withdrawn", "holder": None},
        ("write_row",),
    ),
    "review_lease_for_refused_receipt": (
        _granted(phase="in_review"),
        _review(outcome="refused", slot="revoked"),
        {"holder": "placer-two", "lease_number": 4},
        ("write_row",),
    ),
}


@pytest.mark.parametrize("name", list(CHANGES))
def test_applied_events_change_the_row_and_say_what_to_do(name: str) -> None:
    row, event, change, kinds = CHANGES[name]
    got = _decide(row, event)
    assert got["reason"] == "applied"
    assert got["row"] == row | change
    intents = typing.cast("list[dict[str, object]]", got["intents"])
    assert [i["kind"] for i in intents] == list(kinds)


def test_intent_fields_come_from_the_given_row_and_the_new_hold() -> None:
    row = _granted(
        attempt=2,
        send_number=1,
        assignment=ASSIGNMENT | {"attempt": 2},
        pending=_text(2),
    )
    opened = _decide(row, _receipt(run=_run(attempt=2)))
    none: dict[str, object] = {
        "row_version": None,
        "accepted_number": None,
        "send_number": None,
        "grant_id": None,
        "text_number": None,
        "text_digest": None,
        "first_held_at": None,
        "hold_reason": None,
    }
    assert opened["intents"] == [
        none
        | {
            "kind": "write_row",
            "row_version": "version-a",
            "accepted_number": 1,
            "send_number": 1,
        },
        none | {"kind": "open_pending", "text_number": 2, "text_digest": "text-2"},
    ]
    lapsed = _decide(_granted(), _ev("lease_lapsed", **OWN))
    assert lapsed["intents"] == [
        none
        | {
            "kind": "write_row",
            "row_version": "version-a",
            "accepted_number": 1,
            "send_number": 1,
        },
        none
        | {
            "kind": "name_held",
            "first_held_at": _at(9),
            "hold_reason": "lease_lapsed",
        },
    ]
    revoked = _decide(
        _granted(), _ev("revocation_due", cause="longest_age", lease="live")
    )
    assert revoked["row"] == _granted()
    assert revoked["intents"] == [none | {"kind": "revoke_slot", "grant_id": "grant-5"}]


def test_the_contract_names_the_handler_and_its_models() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    routed = contract["handler_routing"]["handlers"][0]
    hints = typing.get_type_hints(HandlerPlacerRowReducer.handle)
    assert routed["handler"]["name"] == HandlerPlacerRowReducer.__name__
    assert hints["request"] is ModelPlacerRowRequest
    assert hints["return"] is ModelPlacerRowDecision
    assert routed["input_model"].rsplit(".", 1)[1] == "ModelPlacerRowRequest"
    assert routed["output_model"].rsplit(".", 1)[1] == "ModelPlacerRowDecision"
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.placer-row-decided.v1"
    ]
    assert contract["terminal_event"] == "onex.evt.omnimarket.placer-row-decided.v1"
