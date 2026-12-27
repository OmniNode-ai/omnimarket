# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-place does not send a ticket whose work already ended while its text is unchanged (OMN-23376 AC3).

The ledger store is the stand-in program of ``test_queue_place_resend_store``, so the fill's own read runs unchanged.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.sent_criteria import (
    note_sent,
)
from tests.nodes.node_lab_fill_temporal_effect import (
    test_queue_place_resend_store as store,
)

pytestmark = pytest.mark.unit

TICKET = store.TICKET
# The queue clock of the stand-in run is 2026-12-24T19:00Z; this end is older than one day.
OLD = "2026-12-23T08:00:00Z"
ASKS_A = "> - [ ] AC1: a -- falsifier: `uv run pytest tests/test_a.py -q`"


def _brief(criteria: str = ASKS_A, proves: str = "AC1", extra: str = "") -> str:
    return (
        f"## Task\\nfix it\\nticket-criteria: {TICKET}\\n"
        f"{criteria}\\nproves: {proves}{extra}"
    )


@pytest.fixture
def _resend_store() -> None:
    """Replaces the directory's stand-in store: these tests run the real read."""


def _ended(
    outcome: str, cells: str = "", at: str = OLD, lane: str = "q-old"
) -> dict[str, str]:
    return store._terminal(lane, at, outcome, cells)


def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    row: dict[str, str],
    *,
    brief: str | None = None,
    earlier: str | None = None,
) -> store._Run:
    """One queue-place over ``brief``, the queue still holding what lane ``q-old`` ran with."""
    seed = store.HandlerFloorFillWorkQueue.enqueue_documents

    def with_earlier(queue: store.HandlerFloorFillWorkQueue, documents: dict) -> int:
        old = earlier if earlier is not None else _brief()
        queue.put_document(
            "q-old", f"q-old\t{TICKET}\tomnimarket\tlab\t-\t{old}\tsonnet"
        )
        return seed(queue, documents)

    monkeypatch.setattr(
        store.HandlerFloorFillWorkQueue, "enqueue_documents", with_earlier
    )
    return store._Run(monkeypatch, tmp_path, {"rows": [row]}, brief=brief or _brief())


@pytest.mark.parametrize(
    ("outcome", "cells", "said"),
    [
        ("done", "", "done"),
        ("done", " | rsd-check=NO-CHANGE", "done rsd-check=NO-CHANGE"),
        ("NO-CHANGE", "", "NO-CHANGE"),
        ("needs-split", "", "needs-split"),
    ],
)
def test_a_finished_ticket_with_unchanged_text_is_not_sent_and_the_reason_is_named(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    outcome: str,
    cells: str,
    said: str,
) -> None:
    run = _run(monkeypatch, tmp_path, _ended(outcome, cells))
    assert run.placed == []
    assert run.placement["outcome"] == "refused-resend"
    reason = str(run.placement["reason"])
    assert reason.startswith(f"REFUSED-RESEND {TICKET}: ")
    assert f"q-old at {OLD} says {said}" in reason
    assert "unchanged" in reason
    assert run.queue.counts()["refused"] == 1
    assert any("unchanged" in row for row in run.rows)


def test_a_ticked_box_is_not_a_change_of_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ticked = _brief(ASKS_A.replace("[ ]", "[x]"))
    run = _run(monkeypatch, tmp_path, _ended("done"), brief=ticked)
    assert run.placed == []


@pytest.mark.parametrize(
    "brief",
    [
        _brief(f"{ASKS_A}\\n> - [ ] AC2: b"),
        _brief(ASKS_A.replace("AC1: a", "AC1: a, and more")),
        _brief(extra="\\ndifferent-task-from=q-old"),
        _brief(extra="\\naddresses-block=q-old"),
    ],
    ids=["criterion-added", "criterion-reworded", "different-task", "addresses"],
)
def test_a_changed_or_answering_line_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, brief: str
) -> None:
    run = _run(monkeypatch, tmp_path, _ended("done"), brief=brief)
    assert run.placed == ["q-a"]


def test_a_line_for_a_criterion_the_ended_job_did_not_deliver_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = f"{ASKS_A}\\n> - [ ] AC2: b"
    run = _run(
        monkeypatch,
        tmp_path,
        _ended("done"),
        brief=_brief(both, "AC2"),
        earlier=_brief(both, "AC1"),
    )
    assert run.placed == ["q-a"]


@pytest.mark.parametrize("outcome", ["partial", "handed-off", "died"])
def test_an_unfinished_end_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str
) -> None:
    run = _run(monkeypatch, tmp_path, _ended(outcome))
    assert run.placed == ["q-a"]


def test_an_end_older_than_the_hold_hours_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _run(monkeypatch, tmp_path, _ended("done", at="2026-11-01T00:00:00Z"))
    assert run.placed == ["q-a"]


def test_the_hold_hours_come_from_the_settings_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real = store.fill.load_store_setting

    def stored(overlay_id: str, model: type, *args: object, **kwargs: object) -> object:
        if overlay_id == "lane_queue_no_resend":
            return model.model_validate({"hold_hours": 24})
        return real(overlay_id, model, *args, **kwargs)

    monkeypatch.setattr(store.fill, "load_store_setting", stored)
    run = _run(monkeypatch, tmp_path, _ended("done"))
    assert run.placed == ["q-a"]


def test_a_line_whose_earlier_text_is_unknown_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = _run(monkeypatch, tmp_path, _ended("done", lane="q-never-queued"))
    assert run.placed == ["q-a"]


def test_a_lane_name_sent_again_answers_from_what_it_ran_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The queue keeps one brief a name, so a re-used name is judged by the note of its earlier send only."""
    run = _run(monkeypatch, tmp_path, _ended("done", lane="q-a"))
    assert run.placed == ["q-a"]


def test_a_line_is_refused_from_the_note_after_the_ended_lanes_stored_brief_changed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """queue-place sends q-old, q-old ends, its stored brief changes: only the note says what it ran with."""
    shared = store.InMemoryFloorStateStore()
    monkeypatch.setattr(store, "InMemoryFloorStateStore", lambda: shared)
    seed = store.HandlerFloorFillWorkQueue.enqueue_documents

    def as_q_old(queue: store.HandlerFloorFillWorkQueue, documents: dict) -> int:
        line = documents["q-a"].replace("q-a", "q-old", 1)
        return seed(queue, {"q-old": line})

    with monkeypatch.context() as first_send:
        first_send.setattr(
            store.HandlerFloorFillWorkQueue, "enqueue_documents", as_q_old
        )
        sent = store._Run(first_send, tmp_path, {"rows": []}, brief=_brief())
    assert sent.placed == ["q-old"]

    changed = _brief(ASKS_A.replace("AC1: a", "AC1: a, and more"))
    sent.queue.put_document(
        "q-old", f"q-old\t{TICKET}\tomnimarket\tlab\t-\t{changed}\tsonnet"
    )
    ended = store.NOW + timedelta(minutes=1)
    monkeypatch.setattr(store, "NOW", ended + timedelta(minutes=1))
    plan_tick = store.lane_queue.plan_tick

    def after_q_old_claimed(queue: object, **asked: object) -> object:
        # A lane that ended had claimed; unclaimed, its sent line would keep the ticket busy.
        return plan_tick(queue, **{**asked, "claimed": ("q-old",)})

    monkeypatch.setattr(store.lane_queue, "plan_tick", after_q_old_claimed)
    row = _ended("done", at=f"{ended:%Y-%m-%dT%H:%M:%SZ}")
    run = store._Run(monkeypatch, tmp_path, {"rows": [row]}, brief=_brief())

    assert run.placed == []
    assert run.placement["outcome"] == "refused-resend"
    assert "q-old" in str(run.placement["reason"])
    assert "unchanged" in str(run.placement["reason"])


def test_a_continuation_line_with_a_pr_cell_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seed = store.HandlerFloorFillWorkQueue.enqueue_documents

    def with_pr_cell(queue: store.HandlerFloorFillWorkQueue, documents: dict) -> int:
        line = documents["q-a"].replace("\t-\t", "\tomnimarket#12\t", 1)
        return seed(queue, {"q-a": line})

    monkeypatch.setattr(
        store.HandlerFloorFillWorkQueue, "enqueue_documents", with_pr_cell
    )
    run = _run(monkeypatch, tmp_path, _ended("done"))
    assert run.placed == ["q-a"]


def _run_with_notes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    notes: list[tuple[str, str]],
) -> store._Run:
    """``_run`` over a done end, q-old holding one note of sent text per (time, brief)."""
    seed = store.HandlerFloorFillWorkQueue.enqueue_documents

    def with_notes(queue: store.HandlerFloorFillWorkQueue, documents: dict) -> int:
        for at, brief in notes:
            text = store.fill._ticket_text(TICKET, brief.replace("\\n", "\n"))
            assert text is not None
            when = datetime.fromisoformat(at)
            note_sent(
                queue, "q-old", text, when, timedelta(hours=720), store.fill.TEXT_PREFIX
            )
        return seed(queue, documents)

    monkeypatch.setattr(
        store.HandlerFloorFillWorkQueue, "enqueue_documents", with_notes
    )
    return _run(monkeypatch, tmp_path, _ended("done"))


def test_a_lane_whose_only_note_is_after_its_end_is_not_judged_by_its_stored_brief(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The name was sent again after it ended: its stored brief is that of the later send."""
    run = _run_with_notes(monkeypatch, tmp_path, [("2026-12-23T09:00:00Z", _brief())])
    assert run.placed == ["q-a"]


def test_the_last_note_before_the_end_judges_the_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = _brief(ASKS_A.replace("AC1: a", "AC1: a, and more"))
    run = _run_with_notes(
        monkeypatch,
        tmp_path,
        [("2026-12-23T06:00:00Z", first), ("2026-12-23T07:00:00Z", _brief())],
    )
    assert run.placed == []
    assert run.placement["outcome"] == "refused-resend"


def test_an_ended_job_with_no_proves_line_delivered_every_criterion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    earlier = _brief().replace("\\nproves: AC1", "")
    assert "proves:" not in earlier
    run = _run(monkeypatch, tmp_path, _ended("done"), earlier=earlier)
    assert run.placed == []
    assert run.placement["outcome"] == "refused-resend"


# A read-only line is taken with no criterion line quoted, so its ticket text cannot be read.
UNQUOTED = "## Task\\nread it\\nkind: analysis"


@pytest.mark.parametrize("earlier", [_brief(), UNQUOTED], ids=["quoted", "unquoted"])
def test_a_line_that_quotes_no_criterion_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: str
) -> None:
    run = _run(monkeypatch, tmp_path, _ended("done"), brief=UNQUOTED, earlier=earlier)
    assert run.placed == ["q-a"]


def test_a_settings_store_that_fails_keeps_the_contract_hold_hours(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real = store.fill.load_store_setting

    def failing(
        overlay_id: str, model: type, *args: object, **kwargs: object
    ) -> object:
        if overlay_id == "lane_queue_no_resend":
            raise RuntimeError("store down")
        return real(overlay_id, model, *args, **kwargs)

    monkeypatch.setattr(store.fill, "load_store_setting", failing)
    run = _run(monkeypatch, tmp_path, _ended("done"))
    assert run.placed == []
    assert run.placement["outcome"] == "refused-resend"
