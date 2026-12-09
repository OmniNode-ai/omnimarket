# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mechanize brief stays bounded however many rows its class holds.

The recorded case: exception-queue mechanize briefs reached 455 KB, because every row of the class
was pasted verbatim. The rows below are invented fixtures of that shape.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_exception_queue_effect import handler as exception_queue

pytestmark = pytest.mark.unit


def _rows(count: int, evidence_chars: int) -> list[dict[str, str]]:
    return [
        {
            "repo": "repo-a",
            "id": f"i{n}",
            "key": f"k{n}",
            "source": "s",
            "evidence": f"row{n}:" + "e" * evidence_chars,
            "tried": "t",
            "proposed_fix": "p",
        }
        for n in range(count)
    ]


def _brief(tmp_path: Path, rows: list[dict[str, str]]) -> str:
    request = SimpleNamespace(
        row=SimpleNamespace(cls="class-a"), parent="parent-a", state_dir=tmp_path
    )
    path = exception_queue._brief(request, "lane-a", rows, "sonnet")
    return path.read_text(encoding="utf-8")


def test_a_class_with_455_kb_of_rows_writes_a_brief_under_the_bound(
    tmp_path: Path,
) -> None:
    rows = _rows(150, 3000)
    assert sum(len(r["evidence"]) for r in rows) > 450_000
    text = _brief(tmp_path, rows)
    assert len(text.encode("utf-8")) <= exception_queue.BRIEF_MAX_BYTES
    # The newest row is always pasted, and the brief says how many it left out and where they are.
    assert "id: i149" in text
    assert "rows left out" in text
    assert exception_queue.QUEUE_FILE in text
    assert "Opens PR in: repo-a" in text


def test_a_small_class_is_still_pasted_verbatim(tmp_path: Path) -> None:
    rows = _rows(2, 40)
    text = _brief(tmp_path, rows)
    for row in rows:
        assert f"evidence: {row['evidence']}" in text
    assert "rows left out" not in text


def test_a_small_class_keeps_evidence_above_the_field_limit_verbatim(
    tmp_path: Path,
) -> None:
    rows = _rows(2, 3_000)
    rows[0]["evidence"] += "\nnewest detail: " + "証拠" * 200
    text = _brief(tmp_path, rows)
    assert len(text.encode("utf-8")) <= exception_queue.BRIEF_MAX_BYTES
    for row in rows:
        assert f"evidence: {row['evidence']}" in text
    assert "[cut:" not in text
    assert "rows left out" not in text


def test_oversized_unicode_fields_keep_the_newest_row_within_the_byte_bound(
    tmp_path: Path,
) -> None:
    rows = _rows(20, 40)
    for row in rows:
        for field in ("key", "source", "evidence", "tried", "proposed_fix"):
            row[field] = "證" * 20_000
    text = _brief(tmp_path, rows)
    assert len(text.encode("utf-8")) <= exception_queue.BRIEF_MAX_BYTES
    assert "id: i19" in text
    assert "rows left out" in text
    assert str(tmp_path / exception_queue.QUEUE_FILE) in text


def test_a_single_compacted_row_names_its_full_source(tmp_path: Path) -> None:
    rows = _rows(1, 70_000)
    text = _brief(tmp_path, rows)
    assert len(text.encode("utf-8")) <= exception_queue.BRIEF_MAX_BYTES
    assert "id: i0" in text
    assert str(tmp_path / exception_queue.QUEUE_FILE) in text


def test_the_emit_handler_bounds_the_history_it_passes_to_mechanize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
        create_handler_exception_emit,
    )
    from omnimarket.nodes.node_exception_queue_effect.models import (
        ModelExceptionEmitRequest,
        ModelExceptionRow,
    )

    rows = [{**row, "cls": "class-a"} for row in _rows(150, 3_000)]
    (tmp_path / exception_queue.QUEUE_FILE).write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    monkeypatch.setattr(
        exception_queue, "require_lane_model", lambda **_facts: "sonnet"
    )
    result = create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(
            state_dir=tmp_path,
            row=ModelExceptionRow(
                cls="class-a",
                key="newest",
                source="fixture",
                evidence="newest evidence",
                tried="fixture replay",
                proposed_fix="bound the brief",
                repo="repo-a",
            ),
            now="2026-12-03T19:00:00Z",
            epic="OMN-9000",
            ticket_minter=lambda _title, _description, _parent: "OMN-9001",
        )
    )
    assert result.status == "appended"
    assert result.mechanize == "unsent:no-runner"
    text = (tmp_path / "briefs" / "mechanize-class-a.md").read_text(encoding="utf-8")
    assert len(text.encode("utf-8")) <= exception_queue.BRIEF_MAX_BYTES
    assert f"id: {result.id}" in text
    assert "evidence: newest evidence" in text
    assert "rows left out" in text
    assert str(tmp_path / exception_queue.QUEUE_FILE) in text
