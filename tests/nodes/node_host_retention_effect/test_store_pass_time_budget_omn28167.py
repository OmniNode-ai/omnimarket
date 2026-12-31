# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The package store pass keeps a time budget below its unit limit and the next pass goes on (OMN-28167 AC102).

A store too large for one pass ends green with what it did and what is left in a progress record beside the cache; the next
pass evicts the rest without measuring the whole store again.
"""

from __future__ import annotations

import errno
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    CONTRACT_PATH,
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    ScanDeadlineError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
    ModelUvArchiveEntry,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    DAY,
    NOW,
    FakeUv,
    FakeUvArchive,
    make_ports,
    overlay_file,
)
from tests.nodes.node_host_retention_effect.test_host_retention_uv_cap import (
    _GIB,
    _uv_cache,
)

pytestmark = pytest.mark.unit

_INSTALLER_CONTRACT = (
    CONTRACT_PATH.parents[1] / "node_host_installer_registry_units" / "contract.yaml"
)


def _declared() -> dict[str, Any]:
    declared: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text("utf-8"))[
        "retention_bounds"
    ]
    return declared


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _old(name: str) -> ModelUvArchiveEntry:
    return ModelUvArchiveEntry(
        name=name, bytes=10 * _GIB, newest_mtime=NOW - 30 * DAY, linked=False
    )


class _Store(FakeUvArchive):
    """A bucket whose walk yields ``fits`` entries and then runs out of time; removed entries do not come back."""

    def __init__(self, names: list[str], *, fits: int, bucket: str = "archive-v0"):
        super().__init__({bucket: [_old(name) for name in names]})
        self.fits = fits
        self.slow: tuple[str, ...] = ()

    def walk(
        self, bucket_dir: str, *args: Any, **kwargs: Any
    ) -> Iterator[ModelUvArchiveEntry]:
        bucket = self._bucket(bucket_dir)
        if bucket in self.slow:
            raise ScanDeadlineError(
                errno.ETIMEDOUT, "scan past the deadline", bucket_dir, entries=[]
            )
        left = [
            item
            for item in self.entries[bucket]
            if f"{bucket}/{item.name}" not in self.removed
        ]
        yield from left[: self.fits]
        if len(left) > self.fits:
            raise ScanDeadlineError(
                errno.ETIMEDOUT, "scan past the deadline", bucket_dir, entries=[]
            )


class _Uv(FakeUv):
    """A size walk that takes ``walk_seconds`` of the clock and is cut off at the timeout it is given."""

    def __init__(self, clock: _Clock, *, walk_seconds: float, size: int = 90 * _GIB):
        super().__init__(size=size, after=size)
        self.clock = clock
        self.walk_seconds = walk_seconds
        self.timeouts: list[float] = []

    def size_bytes(self, uv_binary: str, cache_dir: str, timeout_s: float) -> int:
        self.timeouts.append(timeout_s)
        if self.walk_seconds > timeout_s:
            self.clock.now += timeout_s
            raise OSError(f"uv cache: no answer in {timeout_s:.0f} s")
        self.clock.now += self.walk_seconds
        return super().size_bytes(uv_binary, cache_dir, timeout_s)


def _pass(
    tmp_path: Path,
    cache: dict[str, object],
    *,
    uv: FakeUv,
    archive: FakeUvArchive,
    clock: _Clock,
    dry_run: bool = False,
) -> ModelHostRetentionResult:
    handler = HandlerHostRetention(
        now=lambda: NOW,
        references=lambda: ProcessReferences(),
        ports=make_ports(uv=uv, uv_archive=archive),
        clock=clock,
    )
    return handler.handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, uv_caches=[cache]),
            classes=("uv_cache",),
            dry_run=dry_run,
        )
    )


def _cache(tmp_path: Path, **fields: Any) -> tuple[Path, dict[str, object]]:
    path = tmp_path / "uv-cache"
    path.mkdir()
    cache = _uv_cache(path, cap_gib=30.0, **fields)
    cache["timeout_seconds"] = 3600
    return path, cache


def _record(path: Path) -> Path:
    return Path(f"{path}{_declared()['uv_cache_progress_suffix']}")


def test_store_pass_time_budget_records_its_part_and_the_next_pass_continues(
    tmp_path: Path,
) -> None:
    path, cache = _cache(tmp_path)
    clock = _Clock()
    archive = _Store([f"old-{n}" for n in range(8)], fits=2)
    first_uv = _Uv(clock, walk_seconds=10)

    first = _pass(tmp_path, cache, uv=first_uv, archive=archive, clock=clock)

    assert first.status == "ok", first
    assert first.errors == ()
    assert [k.reason for k in first.kept] == ["scan_budget_spent"]
    assert archive.removed == ["archive-v0/old-0", "archive-v0/old-1"]
    record = json.loads(_record(path).read_text("utf-8"))
    assert record["left"] == "evict"
    assert record["bytes_left"] == 40 * _GIB
    assert record["freed_bytes"] == 20 * _GIB

    archive.fits = 100
    second_uv = _Uv(clock, walk_seconds=10)
    second = _pass(tmp_path, cache, uv=second_uv, archive=archive, clock=clock)

    assert second.status == "ok", second
    assert second_uv.timeouts == [], "the store is not measured again"
    assert second_uv.prunes == []
    assert archive.removed[2:] == [f"archive-v0/old-{n}" for n in range(2, 6)]
    assert not _record(path).exists()


def test_store_pass_time_budget_holds_when_the_caller_names_no_budget(
    tmp_path: Path,
) -> None:
    _, cache = _cache(tmp_path)
    clock = _Clock()
    uv = _Uv(clock, walk_seconds=10, size=10 * _GIB)

    _pass(tmp_path, cache, uv=uv, archive=FakeUvArchive(), clock=clock)

    assert uv.timeouts == [_declared()["uv_cache_pass_budget_seconds"]]


def test_store_pass_time_budget_is_below_the_unit_limit() -> None:
    units = yaml.safe_load(_INSTALLER_CONTRACT.read_text("utf-8"))
    text = json.dumps(units)
    assert "host-retention-uv-cache-systemd" in text
    unit = next(
        value["host-retention-uv-cache-systemd"]
        for value in units.values()
        if isinstance(value, dict) and "host-retention-uv-cache-systemd" in value
    )
    assert (
        0
        < _declared()["uv_cache_pass_budget_seconds"]
        < unit["schedule"]["run_timeout_s"]
    )


def test_store_pass_time_budget_too_small_to_measure_is_green_once_then_fails(
    tmp_path: Path,
) -> None:
    path, cache = _cache(tmp_path)
    clock = _Clock()
    uv = _Uv(clock, walk_seconds=10**6)

    first = _pass(tmp_path, cache, uv=uv, archive=FakeUvArchive(), clock=clock)

    assert first.status == "ok", first
    assert [k.reason for k in first.kept] == ["scan_budget_spent"]
    assert json.loads(_record(path).read_text("utf-8"))["left"] == "size_walk"

    second = _pass(tmp_path, cache, uv=uv, archive=FakeUvArchive(), clock=clock)

    assert second.status == "failed", second
    assert "two passes" in second.errors[0]


def test_store_pass_time_budget_leaves_a_failure_inside_the_budget_a_failure(
    tmp_path: Path,
) -> None:
    path, cache = _cache(tmp_path)
    cache["timeout_seconds"] = 5
    clock = _Clock()
    uv = _Uv(clock, walk_seconds=10)

    result = _pass(tmp_path, cache, uv=uv, archive=FakeUvArchive(), clock=clock)

    assert result.status == "failed", result
    assert not _record(path).exists()


def test_store_pass_time_budget_spent_on_one_bucket_is_left_when_another_removed(
    tmp_path: Path,
) -> None:
    path, cache = _cache(tmp_path, buckets=("sdists-v9", "archive-v0"))
    clock = _Clock()
    archive = _Store([f"old-{n}" for n in range(8)], fits=100)
    archive.entries["sdists-v9"] = []
    archive.slow = ("sdists-v9",)

    result = _pass(
        tmp_path, cache, uv=_Uv(clock, walk_seconds=1), archive=archive, clock=clock
    )

    assert result.status == "ok", result
    assert result.errors == ()
    assert len(archive.removed) == 6
    assert not _record(path).exists(), "the target was met, nothing is left"


def test_store_pass_time_budget_dry_run_writes_no_record(tmp_path: Path) -> None:
    path, cache = _cache(tmp_path)
    clock = _Clock()
    archive = _Store([f"old-{n}" for n in range(8)], fits=2)

    _pass(
        tmp_path,
        cache,
        uv=_Uv(clock, walk_seconds=1),
        archive=archive,
        clock=clock,
        dry_run=True,
    )

    assert not _record(path).exists()
