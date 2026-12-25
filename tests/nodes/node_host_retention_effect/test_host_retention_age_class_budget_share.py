# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane_results pass shares its one time budget among the age classes of the row (OMN-26097).

The h053 lane_results kind got one 500 s budget and its last class (the nvme2 run folders) was starved: a dry run
spent 486.7 s on entries of the classes before it and reached none of the last class's. Each age class now gets an
equal share of what is left, so a slow first class cannot take the budget of the ones after it.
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


def _two_classes(tmp_path: Path, first_count: int) -> tuple[dict[str, object], Path]:
    first = tmp_path / "lab" / "runs"
    last = tmp_path / "lab" / "reports"
    first.mkdir(parents=True)
    last.mkdir(parents=True)
    for number in range(first_count):
        entry(first, f"rlane-old-{number:04d}", days=30)
    for number in range(3):
        entry(last, f"rlane-old-{number:04d}", days=30)
    fields: dict[str, object] = {
        "lane_run_roots": [str(first), str(last)],
        "age_classes": [
            {
                "name": "first-runs",
                "kind": "lane_results",
                "root": str(first),
                "keep_days": 1,
            },
            {
                "name": "last-runs",
                "kind": "lane_results",
                "root": str(last),
                "keep_days": 1,
            },
        ],
    }
    return fields, last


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


def test_a_slow_first_class_does_not_starve_the_last_class(tmp_path: Path) -> None:
    fields, last = _two_classes(tmp_path, first_count=200)
    removed: list[tuple[str, str, int]] = []
    result = _handler(removed, 1.0).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            classes=("lane_results",),
            class_budget_seconds=120,
        )
    )
    assert any(cls == "first-runs" for cls, _, _ in removed)
    assert any(cls == "last-runs" for cls, _, _ in removed), (
        "the last age class removed nothing: the first class spent the whole budget"
    )
    assert len(list(last.iterdir())) < 3
    assert any("first-runs: time budget spent" in error for error in result.errors)


def test_no_budget_still_runs_every_class_to_the_end(tmp_path: Path) -> None:
    fields, last = _two_classes(tmp_path, first_count=5)
    removed: list[tuple[str, str, int]] = []
    result = _handler(removed, 1000.0).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            classes=("lane_results",),
        )
    )
    assert len(removed) == 8
    assert list(last.iterdir()) == []
    assert result.errors == ()
