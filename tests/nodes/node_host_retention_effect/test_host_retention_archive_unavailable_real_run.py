# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A real run with no archive root says so, once per class, .

A class that archives before removing keeps every over-age entry as ``archive_unavailable`` when the archive root is
absent. A dry run already reports that once per class; a real run reported nothing, so the pass carried no error with zero removed
while finished run directories piled up. Every host, path and number below is fixture data.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    DAY,
    NOW,
    FakeArchive,
    FakeClosure,
    FakeUvArchive,
    entry,
    make_ports,
    results_class,
    run,
)

pytestmark = pytest.mark.unit


def scene(tmp_path: Path) -> tuple[Path, dict[str, Any], FakeClosure]:
    root = tmp_path / "remote-lanes"
    root.mkdir(parents=True)
    old = entry(root, "lane-omega", days=10)
    fields = {
        "age_classes": [
            results_class(
                root, keep_days=7, archive=True, lane_pattern="lane-(?P<lane>[a-z]+)"
            )
        ]
    }
    return old, fields, FakeClosure({"omega": NOW - 10 * DAY})


def test_real_run_without_archive_root_names_count_and_bytes_kept(
    tmp_path: Path,
) -> None:
    old, fields, closure = scene(tmp_path)

    result = run(
        tmp_path,
        fields,
        ports=make_ports(closure=closure, archive=FakeArchive(None)),
    )

    assert old.exists()
    assert result.errors == (
        "receipts-a: archive root unavailable: kept 1 entries (8192 bytes), "
        "removed nothing",
    )
    assert result.totals[0].removed_count == 0


def test_real_run_with_archive_root_archives_and_carries_no_error(
    tmp_path: Path,
) -> None:
    old, fields, closure = scene(tmp_path)

    result = run(
        tmp_path,
        fields,
        ports=make_ports(closure=closure, archive=FakeArchive(tmp_path / "archive")),
    )

    assert not old.exists()
    assert result.errors == ()
    assert result.totals[0].archived_count == 1


def test_a_failing_uv_cache_and_the_lane_results_class_both_appear(
    tmp_path: Path,
) -> None:
    old, fields, closure = scene(tmp_path)
    cache = tmp_path / "uv-cache"
    cache.mkdir()
    fields["uv_caches"] = [
        {
            "path": str(cache),
            "uv_binary": "uv",
            "timeout_seconds": 900,
            "free_disk": {
                "min_free_gib": 50.0,
                "target_free_gib": 60.0,
                "buckets": ["archive-v0"],
                "keep_days": 7.0,
            },
        }
    ]

    class Raising(FakeUvArchive):
        def scan(self, *args: Any, **kwargs: Any) -> list[Any]:
            raise PermissionError(13, "Permission denied", str(cache / "archive-v0"))

    result = run(
        tmp_path,
        fields,
        ports=make_ports(
            closure=closure, archive=FakeArchive(None), uv_archive=Raising({})
        ),
    )

    assert old.exists()
    joined = "\n".join(result.errors)
    assert "receipts-a: archive root unavailable: kept 1 entries" in joined
    assert "uv_cache" in joined
