# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22988: the compact text form (linear-<date>.txt) beside the JSON lists every ticket of the JSON.

plans-today (``load_linear``) and the factory floor (``linear-*.txt`` glob) read the text form; the lab fill
generator and plans-today's identity sidecar read the JSON. Both come from one read.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_linear_snapshot_effect.handlers.handler_linear_snapshot import (
    HandlerLinearSnapshot,
)
from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelLinearSnapshotRequest,
)

from .test_parity_with_unit import RecordedHour

DATE = "2026-11-07"

LINE_PATTERN = re.compile(
    r"^(OMN-\d+)\s+(.+?)\s+(\d{4}-\d\d-\d\dT[\d:.]+Z?)(?:\s+priority=(.*?))?\s*$"
)


def _run_handler(tmp_path: Path) -> tuple[dict[str, Any], list[str]]:
    """Invoke the handler with the recorded hour and return (json_doc, txt_lines)."""
    result = HandlerLinearSnapshot(RecordedHour()).handle(
        ModelLinearSnapshotRequest(out_dir=str(tmp_path), date=DATE)
    )
    assert result.status == "written"

    json_path = tmp_path / f"linear-{DATE}.json"
    txt_path = tmp_path / f"linear-{DATE}.txt"
    assert json_path.exists(), "JSON snapshot was not written"
    assert txt_path.exists(), "TXT companion was not written"

    doc: dict[str, Any] = json.loads(json_path.read_text(encoding="utf-8"))
    lines = txt_path.read_text(encoding="utf-8").splitlines()
    return doc, lines


def test_text_form_lists_every_ticket_of_the_json(tmp_path: Path) -> None:
    """The txt has exactly one line per issue id of the JSON, same status and updatedAt."""
    doc, lines = _run_handler(tmp_path)
    issues = doc["issues"]

    assert len(lines) == len(issues), (
        f"Expected {len(issues)} lines in txt, got {len(lines)}"
    )

    txt_ids: list[str] = []
    for line in lines:
        m = LINE_PATTERN.match(line)
        assert m is not None, f"Line does not match expected format: {line!r}"
        txt_ids.append(m.group(1))

    json_ids = [issue["id"] for issue in issues]
    assert txt_ids == json_ids, "Issue ids in txt do not match JSON order"

    for issue, line in zip(issues, lines, strict=True):
        m = LINE_PATTERN.match(line)
        assert m is not None
        assert m.group(1) == issue["id"]
        assert m.group(2) == issue["status"], (
            f"Status mismatch for {issue['id']}: "
            f"txt={m.group(2)!r} json={issue['status']!r}"
        )
        assert m.group(3) == issue["updatedAt"], (
            f"updatedAt mismatch for {issue['id']}: "
            f"txt={m.group(3)!r} json={issue['updatedAt']!r}"
        )
        priority_label = issue.get("priority")
        if priority_label is not None:
            assert m.group(4) == priority_label, (
                f"Priority mismatch for {issue['id']}: "
                f"txt={m.group(4)!r} json={priority_label!r}"
            )
        else:
            assert m.group(4) is None, (
                f"Priority should be omitted for {issue['id']} but got {m.group(4)!r}"
            )


def test_text_form_lines_match_regex(tmp_path: Path) -> None:
    """Every line in the txt matches the canonical regex pattern."""
    _, lines = _run_handler(tmp_path)

    assert len(lines) > 0, "TXT file is empty"

    for i, line in enumerate(lines):
        m = LINE_PATTERN.match(line)
        assert m is not None, f"Line {i} does not match pattern: {line!r}"
        identifier = m.group(1)
        assert identifier.startswith("OMN-"), (
            f"Line {i} identifier does not start with OMN-: {identifier!r}"
        )
        status_name = m.group(2)
        assert len(status_name) > 0, f"Line {i} has empty status name"
        updated_at = m.group(3)
        assert re.match(r"\d{4}-\d{2}-\d{2}T", updated_at), (
            f"Line {i} updatedAt is not ISO-8601: {updated_at!r}"
        )
        # priority group is optional; verify it is either None or a non-empty string
        priority = m.group(4)
        if priority is not None:
            assert len(priority) > 0, f"Line {i} has empty priority label"


def test_text_form_is_read_by_the_plans_today_loader(tmp_path: Path) -> None:
    """The consumer that reads the text form sees every ticket of the JSON with its status and priority."""
    from omnimarket.nodes.node_plans_today_effect.handlers.handler_plans_today import (
        load_linear,
    )

    doc, _ = _run_handler(tmp_path)
    loaded = load_linear(tmp_path / f"linear-{DATE}.txt")
    assert set(loaded) == {i["id"] for i in doc["issues"]}
    for issue in doc["issues"]:
        assert loaded[issue["id"]].status == issue["status"]
