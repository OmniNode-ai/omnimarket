# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled retention pass covers the runner work mounts, a uv cache over its cap, and ended-lane run folders.

A host row holds a runner group over its keep_gib, a uv cache over cap_gib that holds only sdists entries and a linked
archive entry, and an ended lane's run folder two days old. The pass the unit runs with no arguments (the tick's default
classes, each with its own budget) must evict the runner entries down to keep_gib, shrink the uv cache to its cap by
evicting sdists entries (never the linked archive entry), and remove the ended lane's run folder. A lane that ended
minutes ago keeps its folder until the declared window, a lane still holding a CLAIM never loses it, and a run folder's
context folder keeps its own longer window.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
    load_bounds,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    LaneLedgerState,
    ProcessReferences,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
    ModelUvArchiveEntry,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    _CLASS_BUDGET_SECONDS,
    _DEFAULT_CLASSES,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    CONTAINER_WORK,
    DAY,
    NOW,
    FakeClosure,
    FakeRunnerRemove,
    FakeUv,
    FakeUvArchive,
    entry,
    loader_fields,
    make_ports,
    overlay_file,
    results_class,
)

pytestmark = pytest.mark.unit

_GIB = 2**30
_LANE_PATTERN = "(?P<lane>.+?)(?:\\.ctx)?"
_HOUR = 3600.0


def test_default_classes_have_positive_budgets_and_uv_cache_covers_walk() -> None:
    assert "runner_work" in _DEFAULT_CLASSES
    for cls in _DEFAULT_CLASSES:
        assert cls in _CLASS_BUDGET_SECONDS, f"Missing budget for default class {cls!r}"
        assert _CLASS_BUDGET_SECONDS[cls] > 0, f"Non-positive budget for {cls!r}"
    assert sum(_CLASS_BUDGET_SECONDS[cls] for cls in _DEFAULT_CLASSES) < 3600
    assert _CLASS_BUDGET_SECONDS["uv_cache"] >= 3 * 593


def test_the_contract_allows_the_sdists_buckets_of_a_uv_cache() -> None:
    buckets = load_bounds().uv_evictable_buckets
    for name in ("sdists-v9", "sdists-v10"):
        assert name in buckets
        assert buckets[name].keep_linked is False
        assert buckets[name].depth == 2


def _default_pass(
    handler: HandlerHostRetention, overlay: str
) -> list[ModelHostRetentionResult]:
    """The tick's pass: each default class in order, with its own budget, restricted to the lane run roots."""
    return [
        handler.handle(
            ModelHostRetentionRequest.model_validate(
                {
                    "host_name": "pool-a",
                    "overlay_file": overlay,
                    "classes": (name,),
                    "lane_run_roots_only": True,
                    "class_budget_seconds": _CLASS_BUDGET_SECONDS[name],
                }
            )
        )
        for name in _DEFAULT_CLASSES
    ]


def _handler(ports: Any) -> HandlerHostRetention:
    return HandlerHostRetention(
        now=lambda: NOW, references=ProcessReferences, ports=ports
    )


def _runs_class(
    runs: Path, terminal_keep_days: float = 1.0, window_hours: int = 240, **fields: Any
) -> Any:
    cls = results_class(
        runs,
        keep_days=1,
        terminal_keep_days=terminal_keep_days,
        lane_pattern=_LANE_PATTERN,
        name="lab-run-runs",
        loader=loader_fields(window_hours=window_hours),
        **fields,
    )
    cls["terminal"]["finished_ignores_age"] = True
    return cls


def test_the_default_pass_trims_runner_work_the_uv_cap_and_an_ended_lane_folder(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "lab" / "runs"
    runs.mkdir(parents=True)
    ended = entry(runs, "rlane-done-ab12cd", days=2, files=3)
    work = tmp_path / "runners" / "1" / "work"
    work.mkdir(parents=True)
    big = entry(work, "big", days=0, files=5)
    uv_path = tmp_path / "uv-cache"
    uv_path.mkdir()
    old = NOW - 30 * DAY
    archive = FakeUvArchive(
        {
            "archive-v0": [
                ModelUvArchiveEntry(
                    name="wheel", bytes=30 * _GIB, newest_mtime=old, linked=True
                )
            ],
            "sdists-v9": [
                ModelUvArchiveEntry(
                    name=f"git/{n}", bytes=30 * _GIB, newest_mtime=old + n, linked=False
                )
                for n in range(2)
            ],
        }
    )
    remover = FakeRunnerRemove(work)
    overlay = overlay_file(
        tmp_path,
        lane_run_roots=[str(runs)],
        age_classes=[_runs_class(runs)],
        runner_groups=[
            {
                "ids": ["1"],
                "container_template": "ci-runner-{id}",
                "container_user": "runner",
                "mounts": [
                    {
                        "host_root_template": str(
                            tmp_path / "runners" / "{id}" / "work"
                        ),
                        "container_root": CONTAINER_WORK,
                        "disposable_patterns": ["*"],
                        "keep_gib": 0.000001,
                    }
                ],
            }
        ],
        uv_caches=[
            {
                "path": str(uv_path),
                "uv_binary": "uv",
                "min_gib": 20,
                "ci_prune": False,
                "timeout_seconds": 1800,
                "cap": {
                    "cap_gib": 40,
                    "buckets": ["archive-v0", "sdists-v9"],
                    "keep_days": 7,
                },
            }
        ],
    )
    handler = _handler(
        make_ports(
            runner_remove=remover,
            uv=FakeUv(size=90 * _GIB, after=90 * _GIB),
            uv_archive=archive,
            closure=FakeClosure({"rlane-done-ab12cd": NOW - 2 * DAY}),
        )
    )

    results = _default_pass(handler, overlay)

    assert [r.status for r in results] == ["ok"] * len(_DEFAULT_CLASSES), results
    assert not ended.exists(), "an ended lane run folder two days old was kept"
    assert not big.exists(), "a runner work entry over keep_gib was kept"
    assert archive.removed == ["sdists-v9/git/0", "sdists-v9/git/1"]
    assert "archive-v0/wheel" not in archive.removed


def _run_folders(tmp_path: Path, terminal_keep_days: float) -> tuple[Path, str]:
    runs = tmp_path / "lab" / "runs"
    runs.mkdir(parents=True)
    return runs, overlay_file(
        tmp_path,
        lane_run_roots=[str(runs)],
        age_classes=[_runs_class(runs, terminal_keep_days)],
    )


def test_a_run_folder_goes_within_the_hour_of_its_terminal_and_not_before(
    tmp_path: Path,
) -> None:
    runs, overlay = _run_folders(tmp_path, 0.04)
    hours_ago = entry(runs, "rlane-a-111111", days=1, files=2)
    minutes_ago = entry(runs, "rlane-b-222222", days=1)
    claimed = entry(runs, "rlane-c-333333", days=5)
    closure = FakeClosure(
        {
            "rlane-a-111111": NOW - 2 * _HOUR,
            "rlane-b-222222": NOW - 0.2 * _HOUR,
            "rlane-c-333333": LaneLedgerState(
                claim=NOW - _HOUR, terminal=NOW - 3 * _HOUR
            ),
        }
    )

    result = _default_pass_class(tmp_path, overlay, closure)

    assert result.status == "ok", result
    assert not hours_ago.exists(), result.kept
    assert minutes_ago.exists()
    assert claimed.exists(), "a lane still holding a CLAIM lost its folder"


def _default_pass_class(
    tmp_path: Path, overlay: str, closure: FakeClosure
) -> ModelHostRetentionResult:
    handler = _handler(make_ports(closure=closure))
    return handler.handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay,
            classes=("lane_results",),
            lane_run_roots_only=True,
        )
    )


def test_a_terminal_window_below_the_contract_floor_is_refused(tmp_path: Path) -> None:
    runs, overlay = _run_folders(tmp_path, 0.0001)
    old = entry(runs, "rlane-a-111111", days=9)

    result = _default_pass_class(
        tmp_path, overlay, FakeClosure({"rlane-a-111111": NOW - 2 * DAY})
    )

    assert result.status == "refused"
    assert old.exists()


def test_the_context_folder_keeps_its_own_longer_window(tmp_path: Path) -> None:
    runs = tmp_path / "lab" / "runs"
    runs.mkdir(parents=True)
    cls = _runs_class(runs, 0.04)
    cls["terminal"]["terminal_keep_days_by_suffix"] = {".ctx": 7}
    overlay = overlay_file(tmp_path, lane_run_roots=[str(runs)], age_classes=[cls])
    folder = entry(runs, "rlane-a-111111", days=1, files=2)
    context = entry(runs, "rlane-a-111111.ctx", days=1)
    closure = FakeClosure({"rlane-a-111111": NOW - 2 * _HOUR})

    result = _default_pass_class(tmp_path, overlay, closure)

    assert result.status == "ok", result
    assert not folder.exists()
    assert context.exists(), "the context folder went with the run folder"
