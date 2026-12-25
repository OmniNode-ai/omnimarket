# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass restricted to lane run roots touches only the lane_results classes that sit on a declared lane run root.

The scheduled unit cannot take arguments, so its default pass is the uv cache, the pre-commit store and the
ended lanes' run folders. The other lane_results classes of a host row (reports, receipts, delegation state)
stay out of that pass, so their archive roots never make it indeterminate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    entry,
    make_ports,
    run,
)

pytestmark = pytest.mark.unit


def _host(tmp_path: Path) -> tuple[dict[str, object], Path, Path]:
    runs = tmp_path / "lab" / "runs"
    runs.mkdir(parents=True)
    reports = tmp_path / "scratch" / "reports"
    reports.mkdir(parents=True)
    entry(runs, "rlane-old-aaaa", days=30)
    entry(reports, "report-old", days=30)
    fields: dict[str, object] = {
        "lane_run_roots": [str(runs)],
        "age_classes": [
            {
                "name": "lane-runs",
                "kind": "lane_results",
                "root": str(runs),
                "keep_days": 1,
            },
            {
                "name": "lane-reports",
                "kind": "lane_results",
                "root": str(reports),
                "keep_days": 7,
            },
        ],
    }
    return fields, runs, reports


def test_a_lane_run_roots_pass_removes_only_the_run_folder_class(
    tmp_path: Path,
) -> None:
    fields, runs, reports = _host(tmp_path)

    result = run(
        tmp_path,
        fields,
        ports=make_ports(),
        classes=("lane_results",),
        lane_run_roots_only=True,
    )

    assert result.status == "ok"
    assert not (runs / "rlane-old-aaaa").exists()
    assert (reports / "report-old").exists()
    assert {Path(i.path).name for i in result.items} == {"rlane-old-aaaa"}


def test_without_the_restriction_both_lane_results_classes_run(
    tmp_path: Path,
) -> None:
    fields, runs, reports = _host(tmp_path)

    result = run(tmp_path, fields, ports=make_ports(), classes=("lane_results",))

    assert not (runs / "rlane-old-aaaa").exists()
    assert not (reports / "report-old").exists()
    assert {Path(i.path).name for i in result.items} == {
        "rlane-old-aaaa",
        "report-old",
    }
