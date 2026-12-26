# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A real run with no archive root says so, once per class, in the pass errors.

An age class that declares ``archive`` keeps every over-age entry as ``archive_unavailable`` when no archive root is set.
The dry run already named that in the pass errors; the real run did not, so the pass read ok with nothing removed while
the over-age finished run directories stayed on disk. Every host, path and number below is fixture data.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect import runtime_host_retention_tick
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    DAY,
    NOW,
    FakeArchive,
    FakeClosure,
    FakeUv,
    entry,
    make_ports,
    overlay_file,
    results_class,
    run,
)

pytestmark = pytest.mark.unit

# tree_bytes counts the directory's own 4 KiB block beside its 4 KiB files.
ONE_FILE_ENTRY_BYTES = 8192
TWO_FILE_ENTRY_BYTES = 12288


def _scene(tmp_path: Path) -> tuple[Path, FakeClosure, dict[str, Any]]:
    root = tmp_path / "remote-lanes"
    root.mkdir(parents=True)
    old = entry(root, "lane-omega", days=10)
    fields = {
        "age_classes": [
            results_class(
                root,
                keep_days=7,
                archive=True,
                lane_pattern="lane-(?P<lane>[a-z]+)",
            )
        ]
    }
    return old, FakeClosure({"omega": NOW - 10 * DAY}), fields


def test_a_real_run_without_an_archive_root_names_the_count_and_bytes_kept(
    tmp_path: Path,
) -> None:
    old, closure, fields = _scene(tmp_path)

    result = run(
        tmp_path,
        fields,
        ports=make_ports(closure=closure, archive=FakeArchive(None)),
    )

    assert old.exists()
    assert result.totals[0].removed_count == 0
    assert result.status == "failed"
    assert result.errors == (
        "receipts-a: archive root unavailable: kept 1 entries "
        f"({ONE_FILE_ENTRY_BYTES} bytes), removed nothing",
    )


def test_the_error_is_once_per_class_with_the_total_of_every_kept_entry(
    tmp_path: Path,
) -> None:
    root = tmp_path / "remote-lanes"
    root.mkdir(parents=True)
    kept = [entry(root, f"lane-{n}", days=10, files=2) for n in ("beta", "omega")]
    fields = {
        "age_classes": [
            results_class(
                root, keep_days=7, archive=True, lane_pattern="lane-(?P<lane>[a-z]+)"
            )
        ]
    }
    closure = FakeClosure({"omega": NOW - 10 * DAY, "beta": NOW - 10 * DAY})

    result = run(
        tmp_path, fields, ports=make_ports(closure=closure, archive=FakeArchive(None))
    )

    assert all(path.exists() for path in kept)
    assert result.errors == (
        "receipts-a: archive root unavailable: kept 2 entries "
        f"({2 * TWO_FILE_ENTRY_BYTES} bytes), removed nothing",
    )


def test_with_an_archive_root_the_entry_is_archived_and_no_error_is_carried(
    tmp_path: Path,
) -> None:
    old, closure, fields = _scene(tmp_path)
    archive = FakeArchive(tmp_path / "archive")

    result = run(tmp_path, fields, ports=make_ports(closure=closure, archive=archive))

    assert not old.exists()
    assert len(archive.archived) == 1
    assert result.errors == ()
    assert result.status == "ok"


def test_a_dry_run_without_an_archive_root_stays_ok(tmp_path: Path) -> None:
    """A dry run removes nothing by design; it reports what a real run would do and does not fail."""
    _, closure, fields = _scene(tmp_path)

    result = run(
        tmp_path,
        fields,
        dry_run=True,
        ports=make_ports(closure=closure, archive=FakeArchive(None)),
    )

    assert result.status == "ok"


class _Alarm:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def publish(self, *, payload: Any, **_: object) -> bool:
        self.sent.append(dict(payload))
        return True


def test_the_tick_reads_not_ok_and_raises_one_alarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old, closure, fields = _scene(tmp_path)
    monkeypatch.setenv("ONEX_HOST_RETENTION_OVERLAY", overlay_file(tmp_path, **fields))
    handler = HandlerHostRetention(
        now=lambda: NOW,
        references=lambda: ProcessReferences(),
        ports=make_ports(closure=closure, archive=FakeArchive(None)),
    )
    alarm = _Alarm()

    code = runtime_host_retention_tick.main(
        [
            "--host",
            "pool-a",
            "--class",
            "lane_results",
            "--state-dir",
            str(tmp_path / "state"),
        ],
        handler=handler,
        publisher=alarm,
    )

    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert old.exists()
    assert code == 3
    assert line["status"] == "failed"
    assert line["per_class"][0]["status"] == "failed"
    assert [sent["status"] for sent in alarm.sent] == ["failed"]


def test_a_failing_uv_cache_and_the_unarchived_class_both_appear_in_the_errors(
    tmp_path: Path,
) -> None:
    old, closure, fields = _scene(tmp_path)
    cache = tmp_path / "uv-cache"
    cache.mkdir()
    fields["uv_caches"] = [
        {
            "path": str(cache),
            "uv_binary": "uv",
            "min_gib": 1,
            "ci_prune": False,
            "timeout_seconds": 60,
        }
    ]
    uv = FakeUv(size=5 * 1024**3, after=5 * 1024**3, fail=True)

    result = run(
        tmp_path,
        fields,
        ports=make_ports(closure=closure, archive=FakeArchive(None), uv=uv),
    )

    assert old.exists()
    assert any("OSError" in e for e in result.errors), result.errors
    assert any(
        e.startswith("receipts-a: archive root unavailable: kept 1 entries")
        for e in result.errors
    ), result.errors
