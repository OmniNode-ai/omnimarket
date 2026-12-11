# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A class has its own time budget and every removal is reported as it happens.

The h105 retention unit ran to its 3600 s limit with nothing recorded per item, so a class that
takes the whole hour starves the ones after it and a killed run leaves no list of what it removed.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    ProcessReferences,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    UID,
    entry,
    make_ports,
    overlay_file,
)

pytestmark = pytest.mark.unit


def _runs(tmp_path: Path, count: int) -> tuple[dict[str, object], Path]:
    runs = tmp_path / "lab" / "runs"
    runs.mkdir(parents=True)
    for number in range(count):
        entry(runs, f"rlane-old-{number:04d}", days=30)
    fields: dict[str, object] = {
        "lane_run_roots": [str(runs)],
        "age_classes": [
            {
                "name": "lane-runs",
                "kind": "lane_results",
                "root": str(runs),
                "keep_days": 1,
            }
        ],
    }
    return fields, runs


def _handler(
    removed: list[tuple[str, str, int]], clock_step: float
) -> HandlerHostRetention:
    ticks = itertools.count(0, 1)
    handler = HandlerHostRetention(
        now=lambda: NOW,
        references=ProcessReferences,
        ports=make_ports(),
        uid=UID,
        clock=lambda: next(ticks) * clock_step,
    )
    handler.on_removed = lambda cls, path, size: removed.append((cls, path, size))
    return handler


def test_each_removal_is_reported_with_its_class_path_and_bytes(
    tmp_path: Path,
) -> None:
    fields, runs = _runs(tmp_path, 3)
    removed: list[tuple[str, str, int]] = []
    result = _handler(removed, 0.0).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            classes=("lane_results",),
        )
    )
    assert result.status == "ok"
    assert sorted(path for _, path, _ in removed) == sorted(
        str(runs / f"rlane-old-{n:04d}") for n in range(3)
    )
    assert {cls for cls, _, _ in removed} == {"lane-runs"}
    assert all(size > 0 for _, _, size in removed)


def test_a_dry_run_reports_no_removal(tmp_path: Path) -> None:
    fields, _ = _runs(tmp_path, 2)
    removed: list[tuple[str, str, int]] = []
    _handler(removed, 0.0).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            classes=("lane_results",),
            dry_run=True,
        )
    )
    assert removed == []


def test_a_spent_class_budget_stops_that_class_and_says_so(tmp_path: Path) -> None:
    fields, runs = _runs(tmp_path, 5)
    removed: list[tuple[str, str, int]] = []
    # The clock moves 10 s per read; a 25 s budget lets a few entries through, not all five.
    result = _handler(removed, 10.0).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            classes=("lane_results",),
            class_budget_seconds=25,
        )
    )
    assert 0 < len(removed) < 5
    assert len(list(runs.iterdir())) == 5 - len(removed)
    assert any("time budget" in error for error in result.errors)


def test_no_budget_means_the_class_runs_to_the_end(tmp_path: Path) -> None:
    fields, runs = _runs(tmp_path, 5)
    removed: list[tuple[str, str, int]] = []
    result = _handler(removed, 1000.0).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            classes=("lane_results",),
        )
    )
    assert len(removed) == 5
    assert list(runs.iterdir()) == []
    assert result.errors == ()
