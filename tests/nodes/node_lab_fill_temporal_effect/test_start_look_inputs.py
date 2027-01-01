# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""start_look exact_inputs: what the look takes, where a missing piece is named, and the count of starts."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_start_look_count
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_start_look import (
    HandlerStartLook,
    code_commit,
    ticket_block,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_start_look_count import (
    HandlerStartLookCount,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_look import (
    ModelStartLookCountRequest,
    ModelStartLookInput,
    ModelStartLookStart,
)

from .start_look_pass import ON, Pass

pytestmark = pytest.mark.unit

_HELD_BY_THE_PASS = (
    "job_text",
    "run_id",
    "attempt",
    "original_submission",
    "original_order",
    "claimed_labels",
    "pending_additions",
)
_NOT_HELD = (
    "ticket_text",
    "ticket_revision",
    "continued_head",
    "contract_labels",
    "acceptances",
)


_HANDLE = HandlerStartLook.handle


def _late(self: HandlerStartLook, request: ModelStartLookInput) -> object:
    time.sleep(0.01)
    return _HANDLE(self, request)


def rows_of(run: Pass) -> list[dict[str, object]]:
    return [json.loads(each) for each in run.row_lines()]


def test_start_look_exact_inputs_are_the_bytes_of_each_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Pass(monkeypatch, tmp_path / "root")
    run.seen()
    rows = rows_of(run)
    assert [row["lane"] for row in rows] == ["q-a", "q-b", "q-c"]
    for row, send in zip(rows, run.sends, strict=True):
        assert row["text_sha256"] == hashlib.sha256(send["text"]).hexdigest()
        assert (row["run_id"], row["attempt"]) == ("run-1", 1)
        assert row["phase"] == "before_start"
        assert row["rule_version"]
        assert row["invocation_id"]
        read, unread = row["inputs_read"], row["inputs_unread"]
        assert isinstance(read, list)
        assert isinstance(unread, list)
        assert set(_HELD_BY_THE_PASS) <= set(read)
        assert set(_NOT_HELD) <= set(unread)
    assert len({row["invocation_id"] for row in rows}) == 3


def test_start_look_exact_inputs_missing_pieces_are_named_and_never_clean(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Pass(monkeypatch, tmp_path / "root")
    run.seen()
    for row in rows_of(run):
        assert row["answer"] == "not_judged"
        assert {"ticket_text", "ticket_revision"} <= set(row["inputs_unread"])


def test_start_look_exact_inputs_ticket_text_and_revision_come_from_the_job_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    block = "ticket-text: OMN-1 read=2026-12-01T00:00:00Z\n> - [ ] AC1: invented\n"
    run = Pass(
        monkeypatch,
        tmp_path / "root",
        briefs={"q-a": f"Lane kind: ticket\nproves: AC1\n{block}"},
    )
    run.seen()
    (row,) = rows_of(run)
    assert {"ticket_text", "ticket_revision"} <= set(row["inputs_read"])
    assert row["answer"] == "clean"


@pytest.mark.parametrize(
    "text",
    [
        "ticket-criteria: OMN-1\n> - [ ] AC1: a\n",
        "ticket-text: OMN-2 read=2026-12-01T00:00:00Z\n> - [ ] AC1: a\n",
        "ticket-text: OMN-1\n> - [ ] AC1: a\n",
        "```\nticket-text: OMN-1 read=2026-12-01T00:00:00Z\n> - [ ] AC1: a\n```\n",
        "ticket-text: OMN-1 read=2026-12-01T00:00:00Z\nno quoted line\n",
    ],
    ids=["criteria-block", "other-ticket", "no-time", "fenced", "no-lines"],
)
def test_start_look_exact_inputs_no_other_block_is_the_ticket(text: str) -> None:
    assert ticket_block("OMN-1", text) == (None, None)


def test_start_look_exact_inputs_a_row_over_a_limit_is_not_judged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key, why in (
        ("max_text_bytes", "text over the size limit"),
        ("max_look_milliseconds", "over the time limit"),
    ):
        run = Pass(monkeypatch, tmp_path / key, setting={**ON, key: 1})
        if key == "max_look_milliseconds":
            monkeypatch.setattr(HandlerStartLook, "handle", _late)
        run.seen()
        rows = rows_of(run)
        assert len(rows) == 3
        assert {row["answer"] for row in rows} == {"not_judged"}
        assert why in json.dumps(rows[0])


def test_start_look_exact_inputs_a_full_row_file_takes_no_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Pass(monkeypatch, tmp_path / "root", setting={**ON, "max_rows_file_bytes": 1})
    run.seen()
    assert run.row_lines() == []


def test_start_look_exact_inputs_an_input_is_frozen() -> None:
    request = ModelStartLookInput(invocation_id=uuid4(), lane="q", ticket="OMN-1")
    with pytest.raises(ValueError, match="frozen"):
        request.lane = "other"
    row = HandlerStartLook().handle(request)
    assert "job_text" in row.inputs_unread
    assert row.text_sha256 is None
    assert row.answer == "not_judged"


def test_start_look_exact_inputs_commit_is_read_from_the_checkout(
    tmp_path: Path,
) -> None:
    git = tmp_path / "repo" / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/b\n")
    (git / "refs" / "heads" / "b").write_text("c" * 40 + "\n")
    assert code_commit(tmp_path / "repo" / "a.py") == "c" * 40
    (git / "refs" / "heads" / "b").unlink()
    (git / "packed-refs").write_text("d" * 40 + " refs/heads/b\n")
    assert code_commit(tmp_path / "repo" / "a.py") == "d" * 40


def test_start_look_exact_inputs_a_start_without_a_row_is_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Pass(monkeypatch, tmp_path / "root")
    run.seen()
    lines = run.row_lines()
    starts = tuple(
        ModelStartLookStart(run_id="run-1", lane=lane)
        for lane in ("q-a", "q-b", "q-c", "q-never-looked-at")
    )
    count = HandlerStartLookCount().handle(
        ModelStartLookCountRequest(
            starts=starts, row_lines=(*lines[:2], lines[2][: len(lines[2]) // 2])
        )
    )
    assert (count.starts, count.not_judged, count.clean) == (4, 2, 0)
    assert [each.lane for each in count.unknown] == ["q-c", "q-never-looked-at"]


def test_start_look_exact_inputs_the_reader_counts_from_the_rows_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = Pass(monkeypatch, tmp_path / "root")
    run.seen()
    run.join()
    rows = Path(run.config["task_dir"]) / "start-look.jsonl"
    starts = [{"run_id": "run-1", "lane": lane} for lane in ("q-a", "q-z")]
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"starts": starts})))
    assert runtime_start_look_count.main([str(rows)], HandlerStartLookCount()) == 0
    count = json.loads(capsys.readouterr().out)
    assert (count["starts"], count["not_judged"]) == (2, 1)
    assert [each["lane"] for each in count["unknown"]] == ["q-z"]


def test_start_look_exact_inputs_continued_follows_the_line_pull_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Pass(monkeypatch, tmp_path / "root", prs={"q-b": "omnimarket#9001"})
    captured: dict[str, bool] = {}

    def wrapper(self: HandlerStartLook, request: ModelStartLookInput) -> object:
        captured[request.lane] = request.continued
        return _HANDLE(self, request)

    monkeypatch.setattr(HandlerStartLook, "handle", wrapper)
    run.seen()
    rows = rows_of(run)
    assert captured == {"q-a": False, "q-b": True, "q-c": False}
    expected = {"q-a": "agrees", "q-b": "not_judged", "q-c": "agrees"}
    for row in rows:
        findings = row["findings"]
        assert isinstance(findings, list)
        difference = next(
            finding
            for finding in findings
            if isinstance(finding, dict) and finding.get("question") == "difference"
        )
        assert difference["verdict"] == expected[row["lane"]]


def test_start_look_exact_inputs_pending_additions_are_what_the_text_appends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Pass(
        monkeypatch,
        tmp_path / "root",
        briefs={
            "q-a": "Lane kind: ticket\nproves: AC1\nappends-criterion: AC3\ninvented work one",
            "q-b": "Lane kind: ticket\nproves: AC1\ninvented work two",
        },
    )
    captured: dict[str, tuple[str, ...]] = {}

    def wrapper(self: HandlerStartLook, request: ModelStartLookInput) -> object:
        captured[request.lane] = request.pending_additions
        return _HANDLE(self, request)

    monkeypatch.setattr(HandlerStartLook, "handle", wrapper)
    run.seen()
    rows_of(run)
    assert captured["q-a"] == ("AC3",), "q-a pending_additions should be ('AC3',)"
    assert captured["q-b"] == (), "q-b pending_additions should be ()"


def test_start_look_exact_inputs_repair_declared_is_what_the_text_declares(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Pass(
        monkeypatch,
        tmp_path / "root",
        briefs={
            "q-a": "Lane kind: ticket\nproves: AC1\nrepair-of: OMN-2\ninvented work one",
            "q-b": "Lane kind: ticket\nproves: AC1\n```\nrepair-of: OMN-2\n```\ninvented work two",
        },
    )
    captured: dict[str, bool] = {}

    def wrapper(self: HandlerStartLook, request: ModelStartLookInput) -> object:
        captured[request.lane] = request.repair_declared
        return _HANDLE(self, request)

    monkeypatch.setattr(HandlerStartLook, "handle", wrapper)
    run.seen()
    rows_of(run)
    assert captured["q-a"] is True, "q-a repair_declared should be True"
    assert captured["q-b"] is False, "q-b repair_declared should be False"
