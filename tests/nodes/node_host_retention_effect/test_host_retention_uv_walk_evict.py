# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The uv cache class evicts per entry as the walk goes and gives each bucket its own time budget.

The recorded h105 tick sized the whole cache before evicting, so the 900 s budget ran out with 0 bytes freed.
Exemplar: ``test_host_retention_uv_failed_tick.py`` (same node, same fakes). Behaviours:

1. an entry is removed before the walk reads the next one (known bad: scan-everything-then-evict);
2. the real walk yields oldest first and raises ETIMEDOUT past its budget, after the entries it already yielded;
3. each bucket's budget is a share of the class budget, so one slow bucket cannot spend the others' time;
4. a budget error after some bytes were freed still reads ``failed`` with errno ETIMEDOUT recorded.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    FilesystemUvArchive,
    ScanIncompleteError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelUvArchiveEntry,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    FakeDisk,
    FakeUvArchive,
    make_ports,
    overlay_file,
)

pytestmark = pytest.mark.unit

_GIB = 2**30
_DAY = 86400.0
_BUCKETS = ("archive-v0", "git-v0/checkouts")


def _entry(name: str, gib: int, days: float) -> ModelUvArchiveEntry:
    return ModelUvArchiveEntry(
        name=name, bytes=gib * _GIB, newest_mtime=NOW - days * _DAY, linked=False
    )


class _Lazy(FakeUvArchive):
    """A walk that reads one entry at a time and logs ``read:<name>`` and ``remove:<name>`` in order; it can end in a budget error."""

    def __init__(
        self,
        names: list[ModelUvArchiveEntry],
        *,
        then_timeout: bool = False,
        slow_first_bucket: bool = False,
    ) -> None:
        super().__init__({"archive-v0": names})
        self.log: list[str] = []
        self.budgets: list[tuple[str, float]] = []
        self.then_timeout = then_timeout

    def walk(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> Iterator[ModelUvArchiveEntry]:
        self.budgets.append((bucket_dir.rsplit("/", 1)[-1], timeout_s))
        for entry in self.entries.get(self._bucket(bucket_dir), []):
            self.log.append(f"read:{entry.name}")
            yield entry
        if self.then_timeout:
            raise ScanIncompleteError(
                errno.ETIMEDOUT, "scan past the deadline", bucket_dir, entries=[]
            )

    def remove(
        self, bucket_dir: str, name: str, marker_suffix: str | None = None
    ) -> None:
        self.log.append(f"remove:{name}")
        super().remove(bucket_dir, name)


def _run(tmp_path: Path, archive: FakeUvArchive, buckets: tuple[str, ...]):
    cache = tmp_path / "uv-cache"
    cache.mkdir(exist_ok=True)
    overlay = {
        "path": str(cache),
        "uv_binary": "uv",
        "timeout_seconds": 900,
        "free_disk": {
            "min_free_gib": 50.0,
            "target_free_gib": 100.0,
            "buckets": list(buckets),
            "keep_days": 7.0,
        },
    }
    return HandlerHostRetention(
        now=lambda: NOW,
        references=lambda: ProcessReferences(),
        ports=make_ports(uv_archive=archive, disk=FakeDisk(free=3 * _GIB)),
    ).handle(
        ModelHostRetentionRequest(
            host_name="pool-a", overlay_file=overlay_file(tmp_path, uv_caches=[overlay])
        )
    )


def test_each_entry_is_removed_before_the_next_is_read(tmp_path: Path) -> None:
    archive = _Lazy([_entry("a", 20, 90), _entry("b", 20, 80)])
    result = _run(tmp_path, archive, ("archive-v0",))

    assert archive.log == ["read:a", "remove:a", "read:b", "remove:b"]
    assert result.totals[0].freed_bytes == 40 * _GIB


def test_a_spent_budget_after_some_removals_keeps_them_and_reads_failed(
    tmp_path: Path,
) -> None:
    archive = _Lazy([_entry("a", 20, 90), _entry("b", 20, 80)], then_timeout=True)
    result = _run(tmp_path, archive, ("archive-v0",))

    assert result.totals[0].freed_bytes == 40 * _GIB
    assert [d.errno_name for d in result.error_details] == ["ETIMEDOUT"]
    assert result.status == "failed"


def test_each_bucket_gets_a_share_of_the_class_budget(tmp_path: Path) -> None:
    archive = _Lazy([])
    archive.entries = {name: [] for name in _BUCKETS}
    _run(tmp_path, archive, _BUCKETS)

    shares = [seconds for _, seconds in archive.budgets]
    assert len(shares) == 2
    assert shares[0] == pytest.approx(450, abs=1)
    assert all(0 < s <= 900 for s in shares)
    assert shares[1] >= shares[0] - 1, (
        "a bucket that ends early leaves its time to the next"
    )


def test_real_walk_yields_oldest_first_and_stops_at_its_budget(tmp_path: Path) -> None:
    bucket = tmp_path / "archive-v0"
    for name in ("new", "old", "mid"):
        folder = bucket / name
        folder.mkdir(parents=True)
        (folder / "f").write_bytes(b"x" * 10)
        age = {"old": 3000, "mid": 2000, "new": 1000}[name]
        os.utime(folder, (NOW - age, NOW - age))
        os.utime(folder / "f", (NOW - age, NOW - age))
    adapter = FilesystemUvArchive()

    assert [e.name for e in adapter.walk(str(bucket), 1, 60.0)] == [
        "old",
        "mid",
        "new",
    ]

    walker = adapter.walk(str(bucket), 1, 0.0)
    with pytest.raises(ScanIncompleteError) as info:
        list(walker)
    assert info.value.errno == errno.ETIMEDOUT


def test_real_walk_records_an_unreadable_tree_after_yielding_the_rest(
    tmp_path: Path,
) -> None:
    bucket = tmp_path / "archive-v0"
    for name in ("good", "bad"):
        (bucket / name).mkdir(parents=True)
        (bucket / name / "f").write_bytes(b"x")
    os.utime(bucket / "bad", (NOW - 9000, NOW - 9000))
    os.utime(bucket / "good", (NOW - 1000, NOW - 1000))
    (bucket / "bad" / "inner").mkdir()
    (bucket / "bad" / "inner" / "f").write_bytes(b"x")
    os.chmod(bucket / "bad" / "inner", 0)
    if os.access(bucket / "bad" / "inner", os.R_OK):
        os.chmod(bucket / "bad" / "inner", 0o700)
        pytest.skip("running as a user that reads mode 0 folders")
    seen: list[str] = []

    def drain() -> None:
        seen.extend(e.name for e in FilesystemUvArchive().walk(str(bucket), 1, 60.0))

    try:
        with pytest.raises(ScanIncompleteError) as info:
            drain()
    finally:
        os.chmod(bucket / "bad" / "inner", 0o700)
    assert seen == ["good"]
    assert info.value.errno == errno.EACCES
