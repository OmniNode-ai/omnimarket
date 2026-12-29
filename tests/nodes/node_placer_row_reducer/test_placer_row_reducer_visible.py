"""About two hand-made cases per event of node_placer_row_reducer, frozen before its code was written."""

from __future__ import annotations

import importlib
import os

import pytest

from tests.nodes.node_placer_row_reducer.placer_row_builders import FACTS

PACKAGE = os.environ.get(
    "PLACER_ROW_NODE_PACKAGE", "omnimarket.nodes.node_placer_row_reducer"
)


def _at(minute: int) -> str:
    return f"2030-01-01T00:{minute:02d}:00Z"


def _text(number: int) -> dict:
    return {"number": number, "digest": f"text-{number}"}


def _row(**change) -> dict:
    row = {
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


def _marked(**change) -> dict:
    assignment = {
        "grant_id": "grant-5",
        "lease_number": 3,
        "attempt": 1,
        "revision": 1,
        "text_digest": "text-1",
        "send_number": 1,
        "assignment_digest": "digest-5",
    }
    return _row(send_number=1, assignment=assignment) | change


def _granted(**change) -> dict:
    return _marked(consumed=True) | change


def _run(**change) -> dict:
    run = {
        "line_key": "line-7",
        "grant_id": "grant-5",
        "send_number": 1,
        "attempt": 1,
        "revision": 1,
        "lease_number": 3,
        "text_digest": "text-1",
        "assignment_digest": "digest-5",
    }
    return run | change


def _ev(kind: str, **fields) -> dict:
    return {"kind": kind, "at": _at(9)} | fields


OWN = {"holder": "placer-one", "lease_number": 3}
RECEIPT = {
    **OWN,
    "provenance": "target_receipt",
    "lease": "live",
    "run": _run(),
    "outcome": "ok",
    "slot": "taken",
}
WRITE = "write_row"

# name: row, event, fields of the row that change, reason, intent kinds
CASES = {
    "lease_free_line": (
        _row(phase="open", holder=None),
        _ev("lease_asked", holder="placer-two", lease="ended", slot="free"),
        {"holder": "placer-two", "lease_number": 4, "phase": "leased"},
        "applied",
        (WRITE,),
    ),
    "lease_somebody_holds": (
        _row(),
        _ev("lease_asked", holder="placer-two", lease="live", slot="free"),
        {},
        "lease_held",
        (),
    ),
    "review_lease_for_receipt": (
        _granted(phase="in_review"),
        _ev(
            "review_lease_asked",
            provenance="target_receipt",
            holder="placer-two",
            lease="ended",
            run=_run(),
            outcome="ok",
            slot="taken",
        ),
        {"holder": "placer-two", "lease_number": 4},
        "applied",
        (WRITE,),
    ),
    "review_lease_without_receipt": (
        _granted(phase="in_review"),
        _ev(
            "review_lease_asked",
            provenance="target_reading",
            holder="placer-two",
            lease="ended",
            run=_run(),
            outcome="ok",
            slot="taken",
        ),
        {},
        "no_evidence",
        (),
    ),
    "renew_own_lease": (_row(), _ev("lease_renewed", **OWN), {}, "no_change", ()),
    "renew_old_lease": (
        _row(),
        _ev("lease_renewed", holder="placer-one", lease_number=2),
        {},
        "stale",
        (),
    ),
    "lapse_with_grant": (
        _granted(),
        _ev("lease_lapsed", **OWN),
        {"hold": {"first_held_at": _at(9), "reason": "lease_lapsed"}},
        "applied",
        (WRITE, "name_held"),
    ),
    "lapse_without_grant": (_marked(), _ev("lease_lapsed", **OWN), {}, "no_change", ()),
    "mark": (
        _row(),
        _ev(
            "marked",
            **OWN,
            grant_id="grant-5",
            assignment_digest="digest-5",
            facts=FACTS,
        ),
        {"send_number": 1, "assignment": _marked()["assignment"] | {"facts": FACTS}},
        "applied",
        (WRITE,),
    ),
    "mark_twice": (
        _marked(),
        _ev(
            "marked",
            **OWN,
            grant_id="grant-6",
            assignment_digest="digest-6",
            facts=FACTS,
        ),
        {},
        "already_marked",
        (),
    ),
    "consume": (
        _marked(),
        _ev("consume_asked", holder="placer-one", lease="live", run=_run()),
        {"consumed": True},
        "applied",
        (WRITE,),
    ),
    "consume_after_lease_end": (
        _marked(),
        _ev("consume_asked", holder="placer-one", lease="ended", run=_run()),
        {},
        "lease_ended",
        (),
    ),
    "hand_back": (
        _row(),
        _ev("handed_back", **OWN),
        {"phase": "open"},
        "applied",
        (WRITE,),
    ),
    "hand_back_marked": (
        _marked(),
        _ev("handed_back", **OWN),
        {},
        "already_marked",
        (),
    ),
    "release_older_mark": (
        _marked(lease_number=4),
        _ev("release_asked", holder="placer-one", lease_number=4, slot="free"),
        {"assignment": None},
        "applied",
        (WRITE,),
    ),
    "release_current_mark": (
        _marked(),
        _ev("release_asked", **OWN, slot="free"),
        {},
        "mark_current",
        (),
    ),
    "reset_review": (
        _granted(phase="in_review"),
        _ev("reset_asked", slot="revoked"),
        {"phase": "leased", "assignment": None, "consumed": False},
        "applied",
        (WRITE,),
    ),
    "reset_while_slot_taken": (
        _granted(phase="in_review"),
        _ev("reset_asked", slot="taken"),
        {},
        "undecided",
        (),
    ),
    "absent_with_grant": (
        _granted(),
        _ev("read_absent", provenance="target_reading", **OWN),
        {
            "phase": "in_review",
            "hold": {"first_held_at": _at(9), "reason": "read_absent"},
        },
        "applied",
        (WRITE, "name_held"),
    ),
    "absent_from_wrapper": (
        _granted(),
        _ev("read_absent", provenance="wrapper_answer", **OWN),
        {},
        "no_evidence",
        (),
    ),
    "seen": (
        _granted(),
        _ev("seen_running", provenance="target_reading", run=_run()),
        {"start_seen": {"seen_at": _at(9), "provenance": "target_reading"}},
        "applied",
        (WRITE,),
    ),
    "seen_without_grant": (
        _marked(),
        _ev("seen_running", provenance="target_reading", run=_run()),
        {},
        "no_grant",
        (),
    ),
    "receipt_ok": (
        _granted(),
        _ev("receipt_read", **RECEIPT),
        {"phase": "done"},
        "applied",
        (WRITE,),
    ),
    "receipt_first_failure": (
        _granted(),
        _ev("receipt_read", **(RECEIPT | {"outcome": "failed"})),
        {"attempt": 2, "assignment": None, "consumed": False},
        "applied",
        (WRITE,),
    ),
    "slot_revoked_answer": (
        _granted(),
        _ev("slot_revoked", provenance="target_reading", run=_run()),
        {},
        "no_change",
        (),
    ),
    "slot_revoked_other_grant": (
        _granted(),
        _ev("slot_revoked", provenance="target_reading", run=_run(grant_id="grant-4")),
        {},
        "wrong_identity",
        (),
    ),
    "revoke_by_successor": (
        _granted(),
        _ev("revocation_due", cause="successor", lease="ended"),
        {},
        "applied",
        ("revoke_slot",),
    ),
    "revoke_under_live_lease": (
        _granted(),
        _ev("revocation_due", cause="successor", lease="live"),
        {},
        "lease_held",
        (),
    ),
    "unreadable": (_granted(), _ev("target_unreadable"), {}, "no_change", ()),
    "unreadable_broken_row": (
        _row(consumed=True),
        _ev("target_unreadable"),
        {},
        "invalid_row",
        (),
    ),
    "new_text": (
        _marked(),
        _ev("text_accepted", text=_text(2)),
        {"accepted": _text(2)},
        "applied",
        (WRITE,),
    ),
    "new_text_waits_beside_grant": (
        _granted(),
        _ev("text_accepted", text=_text(2)),
        {"pending": _text(2)},
        "applied",
        (WRITE,),
    ),
    "rejected_text": (_row(), _ev("text_rejected", text=_text(2)), {}, "no_change", ()),
    "rejected_text_missing": (_row(), _ev("text_rejected"), {}, "invalid_event", ()),
    "derived": (
        _row(),
        _ev("text_derived", source_number=1, text=_text(2)),
        {"accepted": _text(2)},
        "applied",
        (WRITE,),
    ),
    "derived_from_old": (
        _row(accepted=_text(2)),
        _ev("text_derived", source_number=1, text=_text(3)),
        {},
        "stale",
        (),
    ),
    "verdict_withdraw": (
        _row(),
        _ev("verdict", verdict="withdraw", read_revision=1, read_send_number=0),
        {"phase": "withdrawn", "holder": None},
        "applied",
        (WRITE,),
    ),
    "verdict_complete": (
        _row(),
        _ev("verdict", verdict="complete", read_revision=1, read_send_number=0),
        {},
        "no_evidence",
        (),
    ),
    "audit": (
        _granted(),
        _ev(
            "audited_exit",
            provenance="target_reading",
            run=_run(),
            slot="taken",
            no_process=True,
        ),
        {
            "phase": "in_review",
            "holder": None,
            "assignment": None,
            "consumed": False,
            "exit_recorded": True,
        },
        "applied",
        (WRITE,),
    ),
    "audit_process_alive": (
        _granted(),
        _ev(
            "audited_exit",
            provenance="target_reading",
            run=_run(),
            slot="taken",
            no_process=False,
        ),
        {},
        "no_evidence",
        (),
    ),
    "wrapper": (
        _granted(),
        _ev("wrapper_answered", provenance="wrapper_answer", run=_run()),
        {},
        "no_evidence",
        (),
    ),
    "wrapper_without_run": (
        _granted(),
        _ev("wrapper_answered", provenance="wrapper_answer"),
        {},
        "invalid_event",
        (),
    ),
    "placement": (
        _granted(),
        _ev("placement_verdict", provenance="placement_verdict", run=_run()),
        {},
        "no_evidence",
        (),
    ),
    "placement_without_provenance": (
        _granted(),
        _ev("placement_verdict", run=_run()),
        {},
        "invalid_event",
        (),
    ),
}


def _decide(row: dict, event: dict) -> dict:
    models = importlib.import_module(f"{PACKAGE}.models.model_placer_row")
    handler = importlib.import_module(f"{PACKAGE}.handlers.handler_placer_row_reducer")
    request = models.ModelPlacerRowRequest.model_validate(
        {"row": row, "row_version": "version-a", "event": event}
    )
    decision = handler.HandlerPlacerRowReducer().handle(request)
    return decision.model_dump(mode="json")


@pytest.mark.parametrize("name", list(CASES))
def test_placer_row_reducer_visible_case(name: str) -> None:
    row, event, change, reason, kinds = CASES[name]
    got = _decide(row, event)
    assert got["reason"] == reason
    assert got["row"] == row | change
    assert sorted(i["kind"] for i in got["intents"]) == sorted(kinds)
    for intent in got["intents"]:
        if intent["kind"] == WRITE:
            assert intent["row_version"] == "version-a"
