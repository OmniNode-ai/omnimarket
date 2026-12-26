# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A shared type-check cache loses the folders of lanes that stopped using them (OMN-28167).

The cache is ``<root>/<repository>/<lane>``: each repository folder stays in use for as long as any lane checks that repository,
so the unit that ages out is the lane's folder below it. A cache is rebuilt by the next check, so nothing is archived.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect import runtime_host_retention_tick
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    entry,
    make_ports,
    run,
)

pytestmark = pytest.mark.unit


def mypy_class(root: Path, keep_days: float = 3, **fields: Any) -> dict[str, Any]:
    return {
        "name": "mypy-cache",
        "kind": "mypy_cache",
        "root": str(root),
        "keep_days": keep_days,
        **fields,
    }


def pass_over(tmp_path: Path, root: Path, **kwargs: Any) -> Any:
    return run(
        tmp_path,
        {"age_classes": [mypy_class(root)]},
        ports=make_ports(),
        **kwargs,
    )


def test_an_untouched_lane_folder_goes_and_a_recent_one_and_the_repository_stay(
    tmp_path: Path,
) -> None:
    root = tmp_path / "mypy"
    old = entry(root / "repo-a", "lane-old", days=9)
    new = entry(root / "repo-a", "lane-new", days=1)
    other = entry(root / "repo-b", "lane-old-too", days=9)

    result = pass_over(tmp_path, root)

    assert result.status == "ok", (result.errors, result.refusals)
    assert not old.exists()
    assert not other.exists()
    assert new.is_dir()
    assert (root / "repo-a").is_dir()
    assert (root / "repo-b").is_dir()


def test_a_dry_run_removes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "mypy"
    old = entry(root / "repo-a", "lane-old", days=9)

    result = pass_over(tmp_path, root, dry_run=True)

    assert old.is_dir()
    assert [Path(item.path).name for item in result.items] == ["lane-old"]


def test_a_root_of_another_name_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "work"
    old = entry(root / "repo-a", "lane-old", days=9)

    result = pass_over(tmp_path, root)

    assert result.status == "refused"
    assert old.is_dir()


def test_the_timer_pass_runs_the_class_inside_the_unit_limit() -> None:
    assert "mypy_cache" in runtime_host_retention_tick._DEFAULT_CLASSES
    budgets = runtime_host_retention_tick._CLASS_BUDGET_SECONDS
    assert sum(budgets[c] for c in runtime_host_retention_tick._DEFAULT_CLASSES) < 3600
