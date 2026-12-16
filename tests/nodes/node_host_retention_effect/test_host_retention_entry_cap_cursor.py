# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run-folder walk is bounded by a per-pass entry cap and resumes from a cursor (OMN-22290).

The host retention tick ran out of its time budget on two lab hosts every run, because it judged
the run folders in name order from the start each time. The walk now goes oldest first, judges at
most ``max_entries_per_class`` entries per pass, saves where it stopped, and the next pass resumes
there. A stop on the cap or on the budget with a cursor saved is progress, not an error.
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


def _setup(tmp_path: Path, count: int) -> tuple[dict[str, object], Path]:
    runs = tmp_path / "lab" / "runs"
    runs.mkdir(parents=True)
    # Name order is the reverse of age order: the oldest folder has the last name.
    for number in range(count):
        entry(runs, f"rlane-old-{number:04d}", days=30 + number)
    return {
        "lane_run_roots": [str(runs)],
        "age_classes": [
            {
                "name": "lane-runs",
                "kind": "lane_results",
                "root": str(runs),
                "keep_days": 1,
            }
        ],
    }, runs


def _handler(clock_step: float = 0.0) -> tuple[HandlerHostRetention, list[str]]:
    removed: list[str] = []
    ticks = itertools.count(0, 1)
    handler = HandlerHostRetention(
        now=lambda: NOW,
        references=ProcessReferences,
        ports=make_ports(),
        uid=UID,
        clock=lambda: next(ticks) * clock_step,
    )
    handler.on_removed = lambda _cls, path, _size: removed.append(path)
    return handler, removed


def _request(
    tmp_path: Path, fields: dict[str, object], **extra: object
) -> ModelHostRetentionRequest:
    return ModelHostRetentionRequest(
        host_name="pool-a",
        overlay_file=overlay_file(tmp_path, **fields),
        classes=("lane_results",),
        **extra,  # type: ignore[arg-type]
    )


def test_a_pass_judges_at_most_the_cap_oldest_first_and_is_not_an_error(
    tmp_path: Path,
) -> None:
    fields, runs = _setup(tmp_path, 6)
    handler, removed = _handler()
    cursor = tmp_path / "cursor.json"
    result = handler.handle(
        _request(
            tmp_path, fields, max_entries_per_class=2, resume_cursor_file=str(cursor)
        )
    )
    assert removed == [str(runs / "rlane-old-0005"), str(runs / "rlane-old-0004")]
    assert result.errors == ()
    assert cursor.is_file()


def test_the_next_pass_resumes_after_the_cursor_and_the_last_pass_clears_it(
    tmp_path: Path,
) -> None:
    fields, runs = _setup(tmp_path, 6)
    cursor = tmp_path / "cursor.json"
    seen: list[str] = []
    for _ in range(3):
        handler, removed = _handler()
        handler.handle(
            _request(
                tmp_path,
                fields,
                max_entries_per_class=2,
                resume_cursor_file=str(cursor),
            )
        )
        assert len(removed) == 2
        seen.extend(removed)
    assert len(set(seen)) == 6
    assert list(runs.iterdir()) == []
    handler, removed = _handler()
    handler.handle(
        _request(
            tmp_path, fields, max_entries_per_class=2, resume_cursor_file=str(cursor)
        )
    )
    assert not cursor.exists()


def test_a_spent_budget_with_a_cursor_saves_progress_and_is_not_an_error(
    tmp_path: Path,
) -> None:
    fields, _runs = _setup(tmp_path, 6)
    cursor = tmp_path / "cursor.json"
    handler, removed = _handler(clock_step=10.0)
    result = handler.handle(
        _request(
            tmp_path, fields, class_budget_seconds=25, resume_cursor_file=str(cursor)
        )
    )
    assert 0 < len(removed) < 6
    assert result.errors == ()
    assert cursor.is_file()


def test_a_spent_budget_without_a_cursor_is_still_an_error(tmp_path: Path) -> None:
    fields, _runs = _setup(tmp_path, 6)
    handler, _removed = _handler(clock_step=10.0)
    result = handler.handle(_request(tmp_path, fields, class_budget_seconds=25))
    assert any("time budget spent" in error for error in result.errors)


def test_no_cap_and_no_cursor_runs_to_the_end(tmp_path: Path) -> None:
    fields, runs = _setup(tmp_path, 6)
    handler, removed = _handler()
    handler.handle(_request(tmp_path, fields))
    assert len(removed) == 6
    assert list(runs.iterdir()) == []
