from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.nodes.node_lab_fill_temporal_effect import test_no_resend_omn23376 as t
from tests.nodes.node_lab_fill_temporal_effect import (
    test_queue_place_resend_store as store,
)


@pytest.fixture
def _resend_store() -> None:
    """Real read."""


def test_probe_noted_text(monkeypatch, tmp_path) -> None:
    """q-old was sent by this code, so its text is in the note, and its name's brief was since replaced."""
    seed = store.HandlerFloorFillWorkQueue.enqueue_documents

    def noted(queue, documents):
        text = t.store.fill._ticket_text(t.TICKET, t._brief().replace("\\n", "\n"))
        t.store.fill.note_sent(
            queue, "q-old", text, datetime(2026, 12, 22, tzinfo=UTC),
            t.store.fill.timedelta(hours=720), t.store.fill.TEXT_PREFIX,
        )
        return seed(queue, documents)

    monkeypatch.setattr(store.HandlerFloorFillWorkQueue, "enqueue_documents", noted)
    run = store._Run(monkeypatch, tmp_path, {"rows": [t._ended("done")]}, brief=t._brief())
    assert run.placed == []


def test_probe_continuation(monkeypatch, tmp_path) -> None:
    seed = store.HandlerFloorFillWorkQueue.enqueue_documents

    def with_pr(queue, documents):
        queue.put_document("q-old", f"q-old\t{t.TICKET}\tomnimarket\tlab\t-\t{t._brief()}\tsonnet")
        return seed(queue, {k: v.replace("\tlab\t-\t", "\tlab\tomnimarket#1\t") for k, v in documents.items()})

    monkeypatch.setattr(store.HandlerFloorFillWorkQueue, "enqueue_documents", with_pr)
    brief = t._brief()
    run = store._Run(monkeypatch, tmp_path, {"rows": [t._ended("done")]}, brief=brief)
    assert run.placed == ["q-a"], str(run.answer)


def test_probe_line_with_no_proves(monkeypatch, tmp_path) -> None:
    both = f"{t.ASKS_A}\\n> - [ ] AC2: b"
    new = t._brief(both).replace("\\nproves: AC1", "")
    run = t._run(monkeypatch, tmp_path, t._ended("done"), brief=new, earlier=t._brief(both, "AC1"))
    print("PLACED", run.placed, run.answer)
