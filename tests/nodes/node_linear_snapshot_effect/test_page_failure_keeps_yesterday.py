# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A partial page set keeps the last good file under today's name and names the page that failed."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_linear_snapshot_effect.handlers.handler_linear_snapshot import (
    HandlerLinearSnapshot,
)
from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelLinearSnapshotRequest,
    ModelLinearSnapshotResult,
)
from tests.nodes.node_linear_snapshot_effect.test_page_cap_partial import (
    T0,
    Pages,
    node,
)


def run(
    tmp_path: Path, post: Any, at: datetime = T0, **req: Any
) -> ModelLinearSnapshotResult:
    return HandlerLinearSnapshot(post, now=lambda: at).handle(
        ModelLinearSnapshotRequest(
            out_dir=str(tmp_path), date=at.strftime("%Y-%m-%d"), **req
        )
    )


def failing_on_page(n: int, *batches: list[dict[str, Any]]) -> Any:
    inner = Pages(*batches)

    def post(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        if len(inner.calls) + 1 == n:
            raise RuntimeError("Linear answered 502 Bad Gateway")
        return inner(query, variables)

    return post


def seed_yesterday(tmp_path: Path) -> None:
    run(tmp_path, Pages([node(1), node(2)]))


def test_page_failure_keeps_yesterdays_file_and_names_the_page(tmp_path: Path) -> None:
    seed_yesterday(tmp_path)
    result: ModelLinearSnapshotResult = run(
        tmp_path,
        failing_on_page(2, [node(1)], [node(2)], [node(3)]),
        at=T0 + timedelta(days=1),
    )
    assert result.status == "stale"
    assert "page 2" in result.reason
    doc = json.loads((tmp_path / "linear-2026-11-08.json").read_text("utf-8"))
    assert [i["id"] for i in doc["issues"]] == ["OMN-1", "OMN-2"]


def test_page_cap_with_an_earlier_file_keeps_it_and_names_the_page(
    tmp_path: Path,
) -> None:
    seed_yesterday(tmp_path)
    result = run(
        tmp_path,
        Pages([node(1)], [node(2)], [node(3)]),
        at=T0 + timedelta(days=1),
        max_pages=2,
    )
    assert result.status == "stale"
    assert "page 3" in result.reason
    doc = json.loads((tmp_path / "linear-2026-11-08.json").read_text("utf-8"))
    assert [i["id"] for i in doc["issues"]] == ["OMN-1", "OMN-2"]


def test_page_failure_with_no_earlier_file_is_failed_and_names_the_page(
    tmp_path: Path,
) -> None:
    result = run(tmp_path, failing_on_page(2, [node(1)], [node(2)]))
    assert result.status == "failed"
    assert "page 2" in result.reason
