# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cases of node_work_drive_compute: one state from the rows of a change, and one next step."""

from __future__ import annotations

from itertools import permutations

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_work_drive_compute.handlers.handler_work_drive_compute import (
    HandlerWorkDriveCompute,
    step_owner,
)
from omnimarket.nodes.node_work_drive_compute.models.model_work_drive_compute import (
    EnumChangeState,
    ModelChangeNow,
    ModelWorkDriveAnswer,
    ModelWorkDriveComputeRequest,
    ModelWorkRow,
)

pytestmark = pytest.mark.unit

DRAFT_WORDS = frozenset({"done", "partial"})
HEAD = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
NEXT_HEAD = "0f1e2d3c4b5a69788796a5b4c3d2e1f001234567"


def row(
    stamp: str,
    row_id: str,
    kind: str = "TERMINAL",
    lane: str = "build-one",
    outcome: str | None = "done",
    head: str | None = HEAD,
    verdict: str | None = None,
) -> ModelWorkRow:
    return ModelWorkRow(
        stamp=f"2026-12-30T{stamp}Z",
        row_id=row_id,
        kind=kind,
        lane=lane,
        outcome=outcome,
        head=head,
        verdict=verdict,
    )


START = row("18:00:00", "r01", kind="CLAIM", outcome=None, head=None)
WRITTEN = row("20:22:40", "r02")
BEAT = row("23:00:00", "r03", kind="STATUS", outcome=None, head=None)
PICKED = ModelWorkRow(
    stamp="2026-12-31T03:31:17Z",
    row_id="r04",
    kind="CLAIM",
    lane="read-one",
    outcome=None,
    head=None,
    verdict=None,
)
READ = ModelWorkRow(
    stamp="2026-12-31T04:10:00Z",
    row_id="r05",
    kind="TERMINAL",
    lane="read-one",
    outcome="done",
    head=HEAD,
    verdict="accepted",
)


def now(**changes: object) -> ModelChangeNow:
    values: dict[str, object] = {
        "state": EnumChangeState.OPEN,
        "draft": True,
        "head": HEAD,
        "fresh": True,
        "holds": (),
    }
    values.update(changes)
    return ModelChangeNow.model_validate(values)


def ask(
    rows: tuple[ModelWorkRow, ...],
    seen: ModelChangeNow | None = None,
    generation: int = 0,
    words: frozenset[str] = DRAFT_WORDS,
) -> ModelWorkDriveAnswer:
    request = ModelWorkDriveComputeRequest(
        rows=rows,
        ended_with_draft=words,
        now=seen or now(),
        repository="example-repo",
        number=41,
        generation=generation,
    )
    return HandlerWorkDriveCompute().handle(request).answer


def test_work_drive_state_from_rows_no_end_is_no_head() -> None:
    reader = ask((START,)).reader
    assert (reader.needed, reader.reason, reader.head, reader.writer) == (
        False,
        "no_head",
        None,
        None,
    )


def test_work_drive_state_from_rows_writer_is_named_with_its_row() -> None:
    reader = ask((START, WRITTEN)).reader
    assert (reader.needed, reader.reason) == (True, "reader_needed")
    assert (reader.head, reader.writer, reader.row_id) == (HEAD, "build-one", "r02")
    assert reader.since == "2026-12-30T20:22:40Z"


def test_work_drive_state_from_rows_all_verdicts_is_writer_unseen() -> None:
    reader = ask((row("20:00:00", "r01", lane="read-one", verdict="accepted"),)).reader
    assert (reader.needed, reader.reason, reader.head) == (False, "writer_unseen", HEAD)
    assert (reader.writer, reader.since, reader.row_id) == (None, None, None)


def test_work_drive_state_from_rows_reading_with_verdict_is_read() -> None:
    reader = ask((WRITTEN, READ)).reader
    assert (reader.needed, reader.reason) == (False, "read")


def test_work_drive_state_from_rows_reading_without_verdict_is_unclear() -> None:
    silent = row("21:00:00", "r03", lane="read-one")
    reader = ask((WRITTEN, silent)).reader
    assert (reader.needed, reader.reason) == (False, "reading_unclear")


def test_work_drive_state_from_rows_unfinished_writer_is_named() -> None:
    reader = ask((row("20:22:40", "r02", outcome="failed"),)).reader
    assert (reader.needed, reader.reason) == (False, "writer_not_finished")


def test_work_drive_state_from_rows_claim_after_end_is_claimed() -> None:
    reader = ask((WRITTEN, PICKED)).reader
    assert (reader.needed, reader.reason) == (False, "claimed")


@pytest.mark.parametrize("stamp", ["20:22:40", "19:00:00"])
def test_work_drive_state_from_rows_claim_not_later_does_not_count(stamp: str) -> None:
    claim = row(stamp, "r09", kind="CLAIM", lane="read-one", outcome=None, head=None)
    assert ask((WRITTEN, claim)).reader.reason == "reader_needed"


def test_work_drive_state_from_rows_writer_claim_does_not_count() -> None:
    again = row("21:00:00", "r03", kind="CLAIM", outcome=None, head=None)
    assert ask((WRITTEN, again)).reader.reason == "reader_needed"


def test_work_drive_state_from_rows_four_orders_give_one_state() -> None:
    rows = (START, WRITTEN, PICKED, READ)
    orders = list(permutations(rows))[::7]
    assert len(orders) >= 4
    assert {ask(order).model_dump_json() for order in orders} == {
        ask(rows).model_dump_json()
    }


def test_work_drive_state_from_rows_row_twice_gives_the_same_state() -> None:
    assert ask((WRITTEN, START, WRITTEN)) == ask((START, WRITTEN))


def test_work_drive_state_from_rows_writer_ending_twice_is_the_first_end() -> None:
    again = row("22:00:00", "r03")
    reader = ask((again, WRITTEN)).reader
    assert (reader.reason, reader.row_id) == ("reader_needed", "r02")


def test_work_drive_state_from_rows_short_head_is_the_same_revision() -> None:
    # A refused verdict is not a read: the newest verdict decides.
    short = row("21:00:00", "r03", lane="read-one", head=HEAD[:7], verdict="refused")
    assert ask((WRITTEN, short)).reader.reason == "refused"


def test_work_drive_state_from_rows_reading_before_the_writer_end_counts() -> None:
    early = row("19:00:00", "r00", lane="read-one", verdict="accepted")
    reader = ask((early, WRITTEN)).reader
    assert (reader.reason, reader.writer) == ("read", "build-one")


def test_work_drive_state_from_rows_newest_end_is_not_taken_as_writer() -> None:
    later = row("22:00:00", "r03", lane="read-one")
    reader = ask((WRITTEN, later)).reader
    assert (reader.writer, reader.row_id) == ("build-one", "r02")


def test_work_drive_state_from_rows_new_head_does_not_keep_the_old_reading() -> None:
    refused = row("21:00:00", "r03", lane="read-one", verdict="refused")
    rewritten = row("22:00:00", "r04", lane="build-two", head=NEXT_HEAD)
    reader = ask((WRITTEN, refused, rewritten), now(head=NEXT_HEAD)).reader
    assert (reader.reason, reader.head, reader.writer) == (
        "reader_needed",
        NEXT_HEAD,
        "build-two",
    )


@pytest.mark.parametrize(
    ("known", "moment", "reason"),
    [
        ((START,), "20:00:00", "no_head"),
        ((START, WRITTEN), "20:22:40", "reader_needed"),
        ((START, WRITTEN, BEAT), "23:00:00", "reader_needed"),
        ((START, WRITTEN, BEAT, PICKED), "03:31:17", "claimed"),
        ((START, WRITTEN, BEAT, PICKED, READ), "04:10:00", "read"),
    ],
)
def test_work_drive_state_from_rows_recorded_case_at_each_moment(
    known: tuple[ModelWorkRow, ...], moment: str, reason: str
) -> None:
    answer = ask(known)
    assert answer.reader.reason == reason, moment
    assert answer.step.due is (reason == "reader_needed"), moment


@pytest.mark.parametrize("draft", [True, False, None])
def test_work_drive_next_step_reader_is_due(draft: bool | None) -> None:
    step = ask((WRITTEN,), now(draft=draft)).step
    assert (step.due, step.reason) == (True, "reader_due")


def test_work_drive_next_step_not_needed_keeps_the_reason() -> None:
    answer = ask((WRITTEN, PICKED))
    assert (answer.step.due, answer.step.reason) == (False, "claimed")
    assert answer.obligation_id == ask((WRITTEN,)).obligation_id


def test_work_drive_next_step_id_needs_a_read_head() -> None:
    assert ask((WRITTEN,), now(head=None)).obligation_id is None


@pytest.mark.parametrize(
    ("reason", "owner"),
    [
        ("reader_due", "reader"),
        ("claimed", "reader"),
        ("reading_unclear", "reader"),
        ("no_head", "writer"),
        ("writer_unseen", "writer"),
        ("writer_not_finished", "writer"),
        ("head_moved", "reader"),
        ("refused", "writer"),
        ("held", "holder"),
        ("change_unread", "observer"),
        ("read", "nobody"),
        ("closed", "nobody"),
    ],
)
def test_work_drive_next_step_owner_of_each_reason(reason: str, owner: str) -> None:
    assert step_owner(reason) == owner


@pytest.mark.parametrize("word", ["", "Reader_due", "unknown_word"])
def test_work_drive_next_step_owner_refuses_another_word(word: str) -> None:
    with pytest.raises(ValueError, match=word or "reason"):
        step_owner(word)


def test_work_drive_next_step_answer_names_its_owner() -> None:
    assert ask((WRITTEN,)).owner == "reader"
    # A moved head belongs to the reader, not the writer.
    assert ask((WRITTEN,), now(head=NEXT_HEAD)).owner == "reader"
    assert ask((WRITTEN,), now(holds=("wait",))).owner == "holder"
    assert ask((START,)).owner == "writer"


@pytest.mark.parametrize(
    "changes",
    [{"state": None}, {"head": None}, {"holds": None}, {"fresh": False}],
)
def test_work_drive_next_step_unread_change_is_not_due(
    changes: dict[str, object],
) -> None:
    step = ask((WRITTEN,), now(**changes)).step
    assert (step.due, step.reason) == (False, "change_unread")


@pytest.mark.parametrize("state", [EnumChangeState.MERGED, EnumChangeState.CLOSED])
def test_work_drive_next_step_not_open_is_closed(state: EnumChangeState) -> None:
    assert ask((WRITTEN,), now(state=state)).step.reason == "closed"


def test_work_drive_next_step_other_head_has_moved() -> None:
    live = claim("fix-two", "2026-12-31T05:00:00Z", ended=False)
    assert ask((WRITTEN, live), now(head=NEXT_HEAD)).step.reason == "head_moved"
    assert ask((WRITTEN,), now(head=NEXT_HEAD)).step.reason == "reader_due"


def test_work_drive_next_step_accepted_at_old_head_with_new_head_now_is_head_moved() -> (
    None
):
    live = claim("fix-two", "2026-12-31T05:00:00Z", ended=False)
    answer = ask((WRITTEN, READ, live), now(head=NEXT_HEAD))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        False,
        "head_moved",
        "reader",
    )


def test_work_drive_state_from_rows_refused_verdict_is_refused() -> None:
    refused = row("21:00:00", "r03", lane="read-one", verdict="refused")
    answer = ask((WRITTEN, refused))
    assert answer.reader.reason == "refused"
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "refused",
        "writer",
    )


def test_work_drive_state_from_rows_incomplete_verdict_is_reader_needed() -> None:
    incomplete = row("21:00:00", "r03", lane="read-one", verdict="incomplete")
    answer = ask((WRITTEN, incomplete))
    assert answer.reader.reason == "reader_needed"
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "reader_due",
        "reader",
    )


def test_work_drive_state_from_rows_incomplete_with_later_claim_is_claimed() -> None:
    incomplete = row("21:00:00", "r03", lane="read-one", verdict="incomplete")
    claim = row(
        "22:00:00", "r04", kind="CLAIM", lane="read-two", outcome=None, head=None
    )
    assert ask((WRITTEN, incomplete, claim)).reader.reason == "claimed"


def test_work_drive_state_from_rows_refused_then_accepted_by_third_lane_is_read() -> (
    None
):
    refused = row("21:00:00", "r03", lane="read-one", verdict="refused")
    accepted = row("22:00:00", "r04", lane="read-two", verdict="accepted")
    assert ask((WRITTEN, refused, accepted)).reader.reason == "read"


def test_work_drive_state_from_rows_accepted_then_refused_is_refused() -> None:
    accepted = row("21:00:00", "r03", lane="read-one", verdict="accepted")
    refused = row("22:00:00", "r04", lane="read-two", verdict="refused")
    assert ask((WRITTEN, accepted, refused)).reader.reason == "refused"


def test_work_drive_state_from_rows_unknown_verdict_is_reading_unclear() -> None:
    unknown = row("21:00:00", "r03", lane="read-one", verdict="maybe")
    assert ask((WRITTEN, unknown)).reader.reason == "reading_unclear"


def test_work_drive_state_from_rows_claim_of_ended_lane_gives_reader_due() -> None:
    ended = ModelWorkRow.model_validate({**PICKED.model_dump(), "lane_ended": True})
    answer = ask((WRITTEN, ended))
    assert (answer.step.due, answer.step.reason) == (True, "reader_due")


def test_work_drive_state_from_rows_claim_of_running_lane_gives_claimed() -> None:
    assert ask((WRITTEN, PICKED)).step.reason == "claimed"


def test_work_drive_next_step_accepted_change_merged_now_is_closed() -> None:
    answer = ask((WRITTEN, READ), now(state=EnumChangeState.MERGED))
    assert (answer.step.due, answer.step.reason) == (False, "closed")


def test_work_drive_next_step_accepted_change_unread_now_is_change_unread() -> None:
    answer = ask((WRITTEN, READ), now(fresh=False))
    assert (answer.step.due, answer.step.reason) == (False, "change_unread")


def test_work_drive_next_step_short_head_has_not_moved() -> None:
    assert ask((WRITTEN,), now(head=HEAD[:7])).step.reason == "reader_due"


def test_work_drive_next_step_hold_in_force_is_held() -> None:
    step = ask((WRITTEN,), now(holds=("wait for the owner",))).step
    assert (step.due, step.reason) == (False, "held")


def test_work_drive_next_step_writer_is_never_its_own_reader() -> None:
    own = row("21:00:00", "r03", verdict="accepted")
    assert ask((WRITTEN, own)).step.reason == "reader_due"


def test_work_drive_next_step_id_is_the_same_for_the_same_facts() -> None:
    first = ask((START, WRITTEN)).obligation_id
    assert first is not None
    assert len(first) == 64
    assert ask((WRITTEN, START)).obligation_id == first
    assert ask((START, WRITTEN, START)).obligation_id == first
    assert ask((START, WRITTEN, BEAT)).obligation_id == first


def test_work_drive_next_step_id_holds_no_row_id() -> None:
    other_row = row("20:22:40", "r77")
    assert ask((other_row,)).obligation_id == ask((WRITTEN,)).obligation_id


def test_work_drive_next_step_id_differs_by_head_and_generation() -> None:
    first = ask((WRITTEN,)).obligation_id
    rewritten = row("22:00:00", "r04", head=NEXT_HEAD)
    assert ask((rewritten,), now(head=NEXT_HEAD)).obligation_id not in (first, None)
    assert ask((WRITTEN,), generation=1).obligation_id not in (first, None)


def test_work_drive_next_step_id_is_fixed_for_fixed_facts() -> None:
    assert ask((WRITTEN,)).obligation_id == (
        "714618f9887c151b9bf72b95ea9da977b0dbd2528d780ce4b149edde3cd4b49a"
    )


@pytest.mark.parametrize("head", ["", "a1b2c3"])
def test_work_drive_state_from_rows_too_short_head_is_refused(head: str) -> None:
    with pytest.raises(ValidationError):
        row("20:22:40", "r02", head=head)
    with pytest.raises(ValidationError):
        now(head=head)


REFUSED = ModelWorkRow(
    stamp="2026-12-31T04:10:00Z",
    row_id="r05",
    kind="TERMINAL",
    lane="read-one",
    outcome="done",
    head=HEAD,
    verdict="refused",
)


def claim(lane: str, stamp: str, *, ended: bool) -> ModelWorkRow:
    return ModelWorkRow(
        stamp=stamp,
        row_id=f"claim-{lane}",
        kind="CLAIM",
        lane=lane,
        outcome=None,
        head=None,
        verdict=None,
        lane_ended=ended,
    )


def test_work_drive_next_step_refused_head_wants_a_writer() -> None:
    answer = ask((WRITTEN, REFUSED))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "refused",
        "writer",
    )
    assert answer.obligation_id != ask((WRITTEN,)).obligation_id


def test_work_drive_next_step_refused_head_no_writer_ended_still_wants_a_writer() -> (
    None
):
    """The only end at this head is a refusal: the head needs a repair although no row names who wrote it."""
    answer = ask((REFUSED,))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "refused",
        "writer",
    )
    assert answer.reader.writer is None


def test_work_drive_next_step_refused_head_with_a_live_writer_is_claimed() -> None:
    live = claim("fix-one", "2026-12-31T05:00:00Z", ended=False)
    answer = ask((WRITTEN, REFUSED, live))
    assert (answer.step.due, answer.step.reason) == (False, "claimed")


def test_work_drive_next_step_writer_that_died_wants_a_writer_again() -> None:
    dead = claim("fix-one", "2026-12-31T05:00:00Z", ended=True)
    answer = ask((WRITTEN, REFUSED, dead))
    assert (answer.step.due, answer.step.reason) == (True, "refused")


def test_work_drive_next_step_refusal_of_an_old_head_wants_a_reader_of_the_new() -> (
    None
):
    answer = ask((WRITTEN, REFUSED), now(head=NEXT_HEAD))
    assert (answer.step.due, answer.step.reason) == (True, "reader_due")
    assert answer.accepted_head is None


def test_work_drive_next_step_red_check_wants_a_writer_not_a_reader() -> None:
    answer = ask((WRITTEN,), now(draft=False, required_red=True))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "check_red",
        "writer",
    )


@pytest.mark.parametrize("draft", [True, None])
def test_work_drive_next_step_red_check_of_a_draft_wants_a_reader_not_a_writer(
    draft: bool | None,
) -> None:
    """A draft's required checks are red until it is marked ready, so they say nothing about a repair."""
    answer = ask((WRITTEN,), now(draft=draft, required_red=True))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "reader_due",
        "reader",
    )


def test_work_drive_next_step_red_check_with_no_row_wants_a_writer() -> None:
    answer = ask((), now(draft=False, required_red=True))
    assert (answer.step.due, answer.step.reason) == (True, "check_red")
    assert answer.obligation_id is not None


def test_work_drive_next_step_red_check_with_a_live_lane_is_claimed() -> None:
    live = claim("fix-one", "2026-12-31T05:00:00Z", ended=False)
    answer = ask((WRITTEN, live), now(draft=False, required_red=True))
    assert (answer.step.due, answer.step.reason) == (False, "claimed")


@pytest.mark.parametrize("unread", [{"fresh": False}, {"holds": None}])
def test_work_drive_next_step_red_check_of_an_unread_change_is_not_due(
    unread: dict[str, object],
) -> None:
    answer = ask((), now(draft=False, required_red=True, **unread))
    assert answer.step.due is False


def test_work_drive_next_step_red_check_of_a_held_change_is_held() -> None:
    answer = ask((WRITTEN,), now(draft=False, required_red=True, holds=("stop",)))
    assert (answer.step.due, answer.step.reason) == (False, "held")


def test_work_drive_next_step_one_writer_key_for_refusal_and_red() -> None:
    assert (
        ask((WRITTEN, REFUSED)).obligation_id
        == ask((WRITTEN, REFUSED), now(draft=False, required_red=True)).obligation_id
    )


def test_work_drive_next_step_blocked_writer_goes_to_a_writer() -> None:
    blocked = row("20:22:40", "r02", outcome="blocked").model_copy(
        update={"blocker": "a required check could not run"}
    )
    answer = ask((START, blocked))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        False,
        "writer_blocked",
        "writer",
    )
    assert answer.blocker == "a required check could not run"


@pytest.mark.parametrize("verdict", ["REFUSED", "Refused"])
def test_work_drive_state_from_rows_refused_in_any_case_goes_to_the_writer(
    verdict: str,
) -> None:
    refused = row("21:00:00", "r03", lane="read-one", verdict=verdict)
    answer = ask((WRITTEN, refused))
    assert answer.reader.reason == "refused"
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "refused",
        "writer",
    )


@pytest.mark.parametrize("verdict", ["ACCEPTED", "Accepted"])
def test_work_drive_state_from_rows_accepted_in_any_case_is_read(verdict: str) -> None:
    accepted = row("21:00:00", "r03", lane="read-one", verdict=verdict)
    assert ask((WRITTEN, accepted)).reader.reason == "read"


def test_work_drive_state_from_rows_incomplete_in_capitals_needs_a_reader() -> None:
    incomplete = row("21:00:00", "r03", lane="read-one", verdict="INCOMPLETE")
    assert ask((WRITTEN, incomplete)).reader.reason == "reader_needed"


@pytest.mark.parametrize("verdict", ["ACCEPT", "Refused-twice", " accepted "])
def test_work_drive_state_from_rows_another_word_stays_unclear(verdict: str) -> None:
    other = row("21:00:00", "r03", lane="read-one", verdict=verdict)
    assert ask((WRITTEN, other)).reader.reason == "reading_unclear"


def test_work_drive_state_from_rows_head_of_a_row_that_ends_nothing_is_not_taken() -> (
    None
):
    beat = row(
        "23:00:00", "r03", kind="STATUS", lane="read-one", outcome=None, head=NEXT_HEAD
    )
    reader = ask((WRITTEN, beat)).reader
    assert (reader.reason, reader.head) == ("reader_needed", HEAD)


@pytest.mark.parametrize("verdict", ["REFUSED", "Refused"])
def test_work_drive_next_step_unseen_writer_refused_in_any_case_is_refused(
    verdict: str,
) -> None:
    refused = row("21:00:00", "r03", lane="read-one", verdict=verdict)
    answer = ask((refused,))
    assert (answer.reader.reason, answer.reader.writer) == ("refused", None)
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "refused",
        "writer",
    )


@pytest.mark.parametrize(
    ("outcome", "verdict"),
    [("done", "refused"), ("skipped-owned", None)],
    ids=["late_reading", "late_end_with_no_verdict"],
)
def test_work_drive_state_from_rows_late_end_of_an_old_head_keeps_the_live_head(
    outcome: str, verdict: str | None
) -> None:
    repaired = row("21:00:00", "r03", lane="fix-one", head=NEXT_HEAD)
    late = row("22:00:00", "r04", lane="read-one", outcome=outcome, verdict=verdict)
    answer = ask((WRITTEN, repaired, late), now(head=NEXT_HEAD))
    assert (answer.reader.head, answer.reader.writer) == (NEXT_HEAD, "fix-one")
    assert (answer.step.due, answer.step.reason) == (True, "reader_due")


def test_work_drive_state_from_rows_short_row_head_names_the_live_head() -> None:
    repaired = row("21:00:00", "r03", lane="fix-one", head=NEXT_HEAD[:10])
    late = row("22:00:00", "r04", lane="read-one", verdict="refused")
    answer = ask((WRITTEN, repaired, late), now(head=NEXT_HEAD))
    assert (answer.reader.writer, answer.step.reason) == ("fix-one", "reader_due")


#: The end rows of two changes as the work record holds them: stamp, lane, head, outcome.
_RECORDED_ENDS: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "first_change": (
        ("2026-11-17T03:05:53Z", "run5798-0232", "79c6f1a117", "partial"),
        ("2026-11-17T08:58:00Z", "run5798-0751", "47a86ab53b", "partial"),
        ("2026-11-17T18:19:00Z", "run5798-1650", "79c6f1a117", "partial"),
        ("2026-11-17T19:20:00Z", "run5798-1941", "79c6f1a117", "partial"),
        ("2026-11-17T19:38:00Z", "run5798-1941", "79c6f1a117", "partial"),
        ("2026-11-18T05:48:44Z", "run5798-0511", "79c6f1a117", "partial"),
    ),
    "second_change": (
        ("2026-12-28T14:38:37Z", "q-fix26905-0920", "bb4c095d80", "done"),
        ("2026-12-28T18:51:25Z", "q-rd9510-1715", "bb4c095d80", "done"),
        ("2026-12-28T20:05:48Z", "q-fix9510-1905", "2a1610fcc4", "partial"),
        ("2026-12-28T21:32:36Z", "q-rd9510-2016", "7ec283c51f", "done"),
        ("2026-12-28T21:34:10Z", "q-rd9510-2016", "2a1610fcc4", "skipped-owned"),
    ),
}


@pytest.mark.parametrize(
    ("change", "late_stamp", "live_head", "writer"),
    [
        ("first_change", "2026-11-17T18:19:00Z", "47a86ab53b", "run5798-0751"),
        ("first_change", "2026-11-17T19:20:00Z", "47a86ab53b", "run5798-0751"),
        ("first_change", "2026-11-17T19:38:00Z", "47a86ab53b", "run5798-0751"),
        ("first_change", "2026-11-18T05:48:44Z", "47a86ab53b", "run5798-0751"),
        ("second_change", "2026-12-28T21:34:10Z", "7ec283c51f", "q-rd9510-2016"),
    ],
)
def test_work_drive_state_from_rows_recorded_late_row_of_an_older_head(
    change: str, late_stamp: str, live_head: str, writer: str
) -> None:
    rows = tuple(
        ModelWorkRow(
            stamp=stamp,
            row_id=f"{stamp}-{lane}",
            kind="TERMINAL",
            lane=lane,
            outcome=outcome,
            head=head,
            verdict=None,
        )
        for stamp, lane, head, outcome in _RECORDED_ENDS[change]
        if stamp <= late_stamp
    )
    answer = ask(rows, now(head=live_head))
    assert (answer.reader.head, answer.reader.writer) == (live_head, writer)
    assert (answer.step.due, answer.step.reason) == (True, "reader_due")


def test_work_drive_next_step_late_reading_of_an_old_head_keeps_the_writer_step() -> (
    None
):
    repaired = row("21:00:00", "r03", lane="fix-one", head=NEXT_HEAD)
    refused = row("21:30:00", "r04", lane="read-one", head=NEXT_HEAD, verdict="refused")
    late = row("22:00:00", "r05", lane="read-two", verdict="accepted")
    answer = ask((WRITTEN, repaired, refused, late), now(head=NEXT_HEAD))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        True,
        "refused",
        "writer",
    )


def test_work_drive_state_from_rows_no_end_at_the_live_head_folds_the_newest_end() -> (
    None
):
    repaired = row("21:00:00", "r03", lane="fix-one", head=NEXT_HEAD)
    live = claim("fix-two", "2026-12-31T05:00:00Z", ended=False)
    answer = ask((WRITTEN, repaired, live), now(head="c" * 40))
    reader = answer.reader
    assert (reader.head, reader.writer, reader.since, reader.row_id) == (
        NEXT_HEAD,
        "fix-one",
        "2026-12-30T21:00:00Z",
        "r03",
    )
    assert (answer.step.due, answer.step.reason) == (False, "head_moved")


def test_work_drive_state_from_rows_row_that_ends_nothing_does_not_name_the_head() -> (
    None
):
    beat = row(
        "23:00:00", "r03", kind="STATUS", lane="read-one", outcome=None, head=NEXT_HEAD
    )
    answer = ask((WRITTEN, beat), now(head=NEXT_HEAD))
    # The new head has no writer the rows can name.
    assert (answer.reader.head, answer.reader.writer) == (NEXT_HEAD, None)
    assert answer.step.reason == "reader_due"


def lane_end(lane: str, stamp: str) -> ModelWorkRow:
    return ModelWorkRow(
        stamp=stamp,
        row_id=f"end-{lane}-{stamp}",
        kind="TERMINAL",
        lane=lane,
        outcome="done",
        head=None,
        verdict=None,
    )


@pytest.mark.parametrize("stamp", ["2026-12-31T03:00:00Z", "2026-12-31T04:10:00Z"])
def test_work_drive_next_step_claim_of_a_lane_that_ended_is_released(
    stamp: str,
) -> None:
    taken = claim("read-one", stamp, ended=False)
    answer = ask((WRITTEN, taken, REFUSED))
    assert (answer.step.due, answer.step.reason) == (True, "refused")
    red = ask((WRITTEN, taken, REFUSED), now(draft=False, required_red=True))
    assert (red.step.due, red.step.reason) == (True, "refused")


def test_work_drive_next_step_newest_end_of_a_lane_releases_its_claim() -> None:
    rows = (
        WRITTEN,
        REFUSED,
        claim("fix-one", "2026-12-31T05:00:00Z", ended=False),
        lane_end("fix-one", "2026-12-31T06:00:00Z"),
        lane_end("fix-one", "2026-12-31T04:00:00Z"),
    )
    answer = ask(rows)
    assert (answer.step.due, answer.step.reason) == (True, "refused")


def test_work_drive_next_step_claim_after_the_lanes_end_still_holds() -> None:
    rows = (
        WRITTEN,
        REFUSED,
        claim("read-one", "2026-12-31T05:00:00Z", ended=False),
    )
    answer = ask(rows)
    assert (answer.step.due, answer.step.reason) == (False, "claimed")


def test_work_drive_next_step_red_check_of_a_blocked_writer_gets_no_new_writer() -> (
    None
):
    blocked = row("20:22:40", "r02", outcome="blocked")
    answer = ask((START, blocked), now(draft=False, required_red=True))
    assert (answer.step.due, answer.step.reason, answer.owner) == (
        False,
        "writer_blocked",
        "writer",
    )


def test_work_drive_next_step_only_a_claim_row_holds_the_writer_step() -> None:
    beat = row(
        "23:00:00", "r03", kind="STATUS", lane="fix-one", outcome=None, head=None
    )
    assert ask((WRITTEN, REFUSED, beat)).step.reason == "refused"


def test_work_drive_next_step_red_check_of_a_merged_change_is_closed() -> None:
    merged = now(state=EnumChangeState.MERGED, draft=False, required_red=True)
    answer = ask((WRITTEN,), merged)
    assert (answer.step.due, answer.step.reason) == (False, "closed")


@pytest.mark.parametrize("unread", [{"head": None}, {"state": None}])
def test_work_drive_next_step_red_check_with_no_head_or_state_is_not_due(
    unread: dict[str, object],
) -> None:
    answer = ask((), now(draft=False, required_red=True, **unread))
    assert answer.step.due is False


@pytest.mark.parametrize(
    ("older", "newest", "reason"),
    [("accepted", "refused", "refused"), ("refused", "accepted", "writer_unseen")],
)
def test_work_drive_state_from_rows_newest_verdict_of_an_unseen_writer_decides(
    older: str, newest: str, reason: str
) -> None:
    first = row("21:00:00", "r03", lane="read-one", verdict=older)
    second = row("22:00:00", "r04", lane="read-two", verdict=newest)
    assert ask((first, second)).reader.reason == reason


def test_work_drive_state_from_rows_blocked_writer_gets_no_reader_whatever_the_words() -> (
    None
):
    blocked = row("20:22:40", "r02", outcome="blocked")
    answer = ask((blocked,), words=frozenset({"done", "blocked"}))
    assert (answer.reader.needed, answer.reader.reason) == (False, "writer_blocked")


def test_work_drive_state_from_rows_later_done_writer_at_a_new_head_gets_a_reader() -> (
    None
):
    blocked = row("20:22:40", "r02", outcome="blocked")
    repaired = row("22:00:00", "r03", lane="build-two", head=NEXT_HEAD)
    answer = ask((blocked, repaired), now(head=NEXT_HEAD))
    assert (answer.step.due, answer.step.reason) == (True, "reader_due")
    assert answer.blocker is None


def test_work_drive_next_step_writer_key_is_only_for_a_due_writer_step() -> None:
    failed = row("20:22:40", "r02", outcome="failed")
    answer = ask((failed,))
    assert (answer.step.due, answer.owner) == (False, "writer")
    assert answer.obligation_id == ask((WRITTEN,)).obligation_id


def test_work_drive_state_from_rows_end_row_with_no_head_folds_nothing() -> None:
    headless = row("21:00:00", "r03", lane="read-one", head=None, verdict="refused")
    reader = ask((WRITTEN, headless)).reader
    assert (reader.needed, reader.head, reader.writer) == (True, HEAD, "build-one")
    assert ask((headless,)).reader.reason == "no_head"


def test_work_drive_state_from_rows_silent_row_after_a_verdict_keeps_it() -> None:
    silent = row("20:30:00", "r06", lane="read-two").model_copy(
        update={"stamp": "2026-12-31T05:00:00Z"}
    )
    assert ask((WRITTEN, READ, silent)).reader.reason == "read"


def test_work_drive_state_from_rows_only_a_verdict_word_is_folded() -> None:
    assert row("20:00:00", "r01", verdict="Refused-Twice").verdict == "Refused-Twice"


def test_work_drive_state_from_rows_are_ordered_by_time_before_row_id() -> None:
    earlier = row("20:30:00", "r99", lane="read-one", verdict="accepted")
    later = row("21:00:00", "r00", lane="read-two", verdict="refused")
    assert ask((WRITTEN, earlier, later)).reader.reason == "refused"


def test_work_drive_state_from_rows_of_one_time_are_ordered_by_row_id() -> None:
    accepted = row("21:00:00", "r06", lane="read-one", verdict="accepted")
    refused = row("21:00:00", "r07", lane="read-two", verdict="refused")
    assert ask((WRITTEN, accepted, refused)).reader.reason == "refused"
    assert ask((WRITTEN, refused, accepted)).reader.reason == "refused"


@pytest.mark.parametrize(
    ("heads", "expected"),
    [
        ((NEXT_HEAD, HEAD), "accepted_by_record"),
        ((HEAD, NEXT_HEAD), "reader_due"),
    ],
)
def test_work_drive_next_step_last_accepted_head_of_the_record_counts(
    heads: tuple[str, str], expected: str
) -> None:
    request = ModelWorkDriveComputeRequest(
        rows=(WRITTEN,),
        ended_with_draft=DRAFT_WORDS,
        now=now(),
        repository="example-repo",
        number=41,
        generation=0,
        accepted_heads=tuple(f"example-repo#41@{head}" for head in heads),
    )
    answer = HandlerWorkDriveCompute().handle(request).answer
    assert (answer.step.reason, answer.accepted_head) == (expected, heads[-1])


def test_work_drive_next_step_repository_left_out_by_its_full_name() -> None:
    request = ModelWorkDriveComputeRequest(
        rows=(WRITTEN,),
        ended_with_draft=DRAFT_WORDS,
        now=now(),
        repository="example-org/alpha",
        number=41,
        generation=0,
        left_out_repositories=frozenset({"example-org/alpha"}),
    )
    answer = HandlerWorkDriveCompute().handle(request).answer
    assert (answer.step.reason, answer.step.due) == ("repository_left_out", False)


def test_work_drive_next_step_blocked_writer_stays_blocked_after_a_silent_reading() -> (
    None
):
    blocked = row("20:22:40", "r02", outcome="blocked")
    silent = row("21:00:00", "r03", lane="read-one")
    assert ask((blocked, silent)).step.reason == "writer_blocked"


@pytest.mark.parametrize(
    ("later", "reason"),
    [
        # A reading with no verdict ends no block, at the same head or from the program's reader at a new one.
        (row("21:00:00", "r03", lane="read-one"), "writer_blocked"),
        (row("21:00:00", "r03", lane="reading2-a", head=NEXT_HEAD), "writer_blocked"),
        # A verdict ends a block only on a newer head.
        (
            row("21:00:00", "r03", lane="read-one", verdict="accepted"),
            "writer_blocked",
        ),
        (
            row(
                "21:00:00",
                "r03",
                lane="read-one",
                head=NEXT_HEAD,
                verdict="accepted",
            ),
            "writer_unseen",
        ),
        # A writer's later end: the blocked lane, the program's writer, or a lane that brings a new head.
        (row("21:00:00", "r03"), "reader_due"),
        (row("21:00:00", "r03", lane="writer2-a"), "reader_due"),
        (row("21:00:00", "r03", lane="build-two", head=NEXT_HEAD), "reader_due"),
    ],
    ids=[
        "silent_same_head",
        "silent_program_reader_new_head",
        "verdict_same_head",
        "verdict_newer_head",
        "same_lane",
        "program_writer",
        "new_head",
    ],
)
def test_work_drive_next_step_what_ends_a_writer_block(
    later: ModelWorkRow, reason: str
) -> None:
    blocked = row("20:22:40", "r02", outcome="blocked")
    seen = now(head=later.head)
    assert ask((blocked, later), seen).step.reason == reason


def test_work_drive_next_step_a_verdict_on_an_older_head_ends_no_block() -> None:
    older = row("19:00:00", "r01", lane="build-zero", head=NEXT_HEAD)
    blocked = row("20:22:40", "r02", outcome="blocked")
    reading = row("21:00:00", "r03", lane="read-one", head=NEXT_HEAD, verdict="refused")
    assert ask((older, blocked, reading)).step.reason == "writer_blocked"
