# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fake ports and builders shared by the host retention tests. Every host, path and number is fixture data."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    HostRetentionPorts,
    LaneLedgerState,
    ReceiptReading,
    ScanIncompleteError,
    copy_evidence,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelDiskReading,
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
    ModelLedgerLoader,
    ModelUvArchiveEntry,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

NOW = 2_000_000_000.0
DAY = 86400.0
UID = os.getuid()
CONTAINER_WORK = "actions-runner/_work"
UNREADABLE: Any = object()


class FakeRunnerState:
    """Idle until it has been read ``flips_after`` times, then busy; ``idle=None`` is an unreadable state."""

    def __init__(
        self, idle: bool | None = True, flips_after: int | None = None
    ) -> None:
        self.idle = idle
        self.flips_after = flips_after
        self.reads = 0

    def mount_stats(
        self, container: str, user: str, roots: Sequence[tuple[Path, str]]
    ) -> subprocess.CompletedProcess[str]:
        stats = [root.stat() for root, _ in roots]
        return subprocess.CompletedProcess(
            [], 0, "".join(f"{info.st_dev}:{info.st_ino}\n" for info in stats), ""
        )

    def is_idle(self, container: str) -> bool | None:
        self.reads += 1
        if self.flips_after is not None and self.reads > self.flips_after:
            return False
        return self.idle

    def between_jobs(self, container: str, setup_seconds: int) -> bool:
        return self.is_idle(container) is True


class FakeRunnerRemove:
    """Removes the host copy of the container path it is given, as a bind mount would."""

    def __init__(self, host_root: Path | None = None, fail: bool = False) -> None:
        self.host_root = host_root
        self.fail = fail
        self.calls: list[tuple[str, str]] = []
        self.requests: list[tuple[str, str, tuple[str, ...], str]] = []

    def remove(
        self,
        container: str,
        user: str,
        home_relative_path: str,
        timeout_s: float | None = None,
    ) -> None:
        container_path = home_relative_path
        self.calls.append((container, container_path))
        if self.fail:
            raise OSError("exec refused")
        assert self.host_root is not None
        shutil.rmtree(self.host_root / Path(container_path).name)

    def set_aside(
        self,
        container: str,
        user: str,
        container_root: str,
        names: Sequence[str],
        aside: str,
    ) -> None:
        if self.fail:
            raise OSError("exec refused")
        self.requests.append((container, container_root, tuple(names), aside))
        assert self.host_root is not None
        evicted = self.host_root / ".evicted"
        evicted.mkdir()
        for name in names:
            (self.host_root / name).rename(evicted / name)


class FakeUv:
    def __init__(self, size: int = 0, after: int = 0, fail: bool = False) -> None:
        self.sizes = [size, after]
        self.fail = fail
        self.prunes: list[tuple[str, str, bool]] = []

    def size_bytes(self, uv_binary: str, cache_dir: str, timeout_s: float) -> int:
        return self.sizes.pop(0) if len(self.sizes) > 1 else self.sizes[0]

    def prune(self, uv_binary: str, cache_dir: str, ci: bool, timeout_s: float) -> None:
        if self.fail:
            raise OSError("uv refused")
        self.prunes.append((uv_binary, cache_dir, ci))


class FakeUvArchive:
    """The uv archive port. ``entries`` is a list (the ``archive-v0`` bucket) or a dict bucket -> list; the port records each scan
    (bucket folder, depth) and each removed ``bucket/name`` with its marker suffix (``removed_markers``), can fail a scan (all,
    or the buckets named in ``fail_buckets``) or a remove, and really deletes the folder when given a cache ``root``."""

    def __init__(
        self,
        entries: list[ModelUvArchiveEntry]
        | dict[str, list[ModelUvArchiveEntry]]
        | None = None,
        *,
        fail_scan: bool = False,
        fail_buckets: tuple[str, ...] = (),
        fail_remove: bool = False,
        root: Path | None = None,
    ) -> None:
        if entries is None:
            entries = {}
        self.entries = entries if isinstance(entries, dict) else {"archive-v0": entries}
        self.fail_scan = fail_scan
        self.fail_buckets = fail_buckets
        self.fail_remove = fail_remove
        self.root = root
        self.scans: list[tuple[str, int]] = []
        self.removed: list[str] = []
        self.removed_markers: list[str | None] = []

    def _bucket(self, bucket_dir: str) -> str:
        for bucket in self.entries:
            if bucket_dir.endswith("/" + bucket):
                return bucket
        return ""

    def scan(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> list[ModelUvArchiveEntry]:
        self.scans.append((bucket_dir, depth))
        bucket = self._bucket(bucket_dir)
        if (
            self.fail_scan
            or (bucket and bucket in self.fail_buckets)
            or any(bucket_dir.endswith("/" + name) for name in self.fail_buckets)
        ):
            raise OSError("scan refused")
        return list(self.entries.get(bucket, []))

    def walk(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> Iterator[ModelUvArchiveEntry]:
        """The streaming port over ``scan``: the entries a scan read, then its error."""
        try:
            entries = (
                self.scan(bucket_dir, depth, timeout_s)
                if marker_suffix is None
                else self.scan(bucket_dir, depth, timeout_s, marker_suffix)
            )
        except ScanIncompleteError as exc:
            yield from sorted(exc.entries, key=lambda e: e.newest_mtime)
            raise
        yield from sorted(entries, key=lambda e: e.newest_mtime)

    def remove(
        self, bucket_dir: str, name: str, marker_suffix: str | None = None
    ) -> None:
        if self.fail_remove:
            raise OSError("remove refused")
        self.removed.append(f"{self._bucket(bucket_dir)}/{name}")
        self.removed_markers.append(marker_suffix)
        if self.root is not None:
            shutil.rmtree(self.root / name, ignore_errors=True)


class FakeLanes:
    def __init__(self, lanes: set[str] | None) -> None:
        self.lanes = lanes

    def live_lanes(
        self, run_roots: Sequence[str], receipt_roots: Sequence[str]
    ) -> set[str] | None:
        return self.lanes


class FakeClosure:
    """The lane closure port: ``closed`` maps lane -> its newest TERMINAL epoch (a float) or a full
    ``LaneLedgerState``; ``None`` is an unreadable ledger."""

    def __init__(self, closed: dict[str, float | LaneLedgerState] | None) -> None:
        self.closed = closed
        self.calls: list[ModelLedgerLoader] = []

    def lane_states(
        self, loader: ModelLedgerLoader
    ) -> dict[str, LaneLedgerState] | None:
        self.calls.append(loader)
        if self.closed is None:
            return None
        return {
            lane: value
            if isinstance(value, LaneLedgerState)
            else LaneLedgerState(claim=None, terminal=value)
            for lane, value in self.closed.items()
        }


class FakeReceipts:
    """The lane receipts port: ``readings`` maps a receipt glob pattern -> what its files say; a
    pattern it does not list reads as no files at all."""

    def __init__(self, readings: dict[str, ReceiptReading] | None = None) -> None:
        self.readings = readings or {}
        self.calls: list[tuple[str, str]] = []

    def read(self, root: str, pattern: str) -> ReceiptReading:
        self.calls.append((root, pattern))
        return self.readings.get(
            pattern,
            ReceiptReading(files=0, unreadable=0, not_final=0, newest_mtime=0.0),
        )


class FakeArchive:
    """The archive port: an archive is a one-line file under the declared root (or nowhere when
    ``root`` is None); ``fail_verify`` fails the read-back, ``synced=False`` holds the entry."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        synced: bool = True,
        fail_verify: bool = False,
    ) -> None:
        self._root = root
        self._synced = synced
        self._fail_verify = fail_verify
        self.archived: list[tuple[Path, Path]] = []
        self.verified: list[tuple[Path, Path]] = []

    def root(self, host: str) -> Path | None:
        return self._root

    def archive(self, source: Path, dest: Path) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = b"archive of " + source.name.encode()
        dest.write_bytes(payload)
        self.archived.append((source, dest))
        return len(payload)

    def verify(self, source: Path, dest: Path) -> None:
        if self._fail_verify:
            raise OSError("archive verify failed")
        self.verified.append((source, dest))

    def synced(self, dest: Path) -> bool:
        return self._synced

    def save_evidence(
        self, source: Path, dest_dir: Path, globs: Sequence[str], max_bytes: int
    ) -> int:
        return copy_evidence(source, dest_dir, globs, max_bytes)

    def archivable(self, source: Path) -> bool:
        if source.is_symlink():
            return False
        if not source.is_dir():
            return True
        return not any(
            name in {".git", "memory", "MEMORY.md"} or (current / name).is_symlink()
            for current, dirs, files in ((Path(c), d, f) for c, d, f in os.walk(source))
            for name in (*dirs, *files)
        )


class FakeMounts:
    def __init__(self, sources: set[str] | None) -> None:
        self.sources = sources

    def mount_sources(self) -> set[str] | None:
        return self.sources


class FakeSuperseded:
    """The superseded folder port: ``mounts`` of every container, ``holder`` for a host process of the owner; records each
    emptying and really empties the folder."""

    def __init__(
        self, mounts: Collection[str] | None = (), holder: bool | None = False
    ) -> None:
        self.mounts = mounts
        self.holder = holder
        self.emptied: list[tuple[str, int, str]] = []

    def mount_sources(self) -> set[str] | None:
        return None if self.mounts is None else set(self.mounts)

    def unseen_holder(self, owner_uid: int) -> bool | None:
        return self.holder

    def empty_as(
        self, folder: str, uid: int, gid: int, image: str, timeout_s: float
    ) -> None:
        self.emptied.append((folder, uid, image))
        for child in Path(folder).iterdir():
            shutil.rmtree(child) if child.is_dir() else child.unlink()


class FakeUnits:
    def __init__(self, texts: list[str] | None) -> None:
        self.texts = texts

    def unit_texts(self, roots: Sequence[str]) -> list[str] | None:
        return self.texts


class FakePreCommitStore:
    """Remembers every ``forget`` call; ``fail`` raises OSError, else the declared result."""

    def __init__(
        self,
        result: Literal["forgotten", "unreferenced", "locked"] = "forgotten",
        fail: bool = False,
    ) -> None:
        self.result = result
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    def forget(
        self, index_db: str, repo_path: str
    ) -> Literal["forgotten", "unreferenced", "locked"]:
        self.calls.append((index_db, repo_path))
        if self.fail:
            raise OSError("index refused")
        return self.result


class FakeDisk:
    """Used 80 on the first read and 50 after, of 100; ``free`` (bytes), when given, is every reading's free space."""

    def __init__(self, free: int | None = None) -> None:
        self.reads = 0
        self.free = free

    def reading(self, path: str) -> ModelDiskReading:
        self.reads += 1
        used = 80.0 if self.reads == 1 else 50.0
        return ModelDiskReading(
            path=path,
            used_bytes=int(used),
            total_bytes=100,
            used_percent=used,
            free_bytes=int(100 - used) if self.free is None else self.free,
        )


def make_ports(
    *,
    runner_state: Any = None,
    runner_remove: Any = None,
    uv: Any = None,
    uv_archive: Any = None,
    lanes: Any = None,
    mounts: Any = None,
    units: Any = None,
    pre_commit: Any = None,
    closure: Any = None,
    receipts: Any = None,
    archive: Any = None,
    disk: Any = None,
    superseded: Any = None,
) -> HostRetentionPorts:
    return HostRetentionPorts(
        runner_state=runner_state or FakeRunnerState(),
        runner_remove=runner_remove or FakeRunnerRemove(),
        uv_cache=uv or FakeUv(),
        uv_archive=uv_archive or FakeUvArchive(),
        lane_liveness=lanes or FakeLanes(set()),
        container_mounts=mounts or FakeMounts(set()),
        unit_files=units or FakeUnits([]),
        disk=disk or FakeDisk(),
        pre_commit_store=pre_commit or FakePreCommitStore(),
        # An explicit FakeClosure(None) (an unreadable ledger) must pass through.
        lane_closure=closure if closure is not None else FakeClosure({}),
        lane_receipts=receipts or FakeReceipts(),
        archive=archive or FakeArchive(),
        superseded=superseded or FakeSuperseded(),
    )


def age(path: Path, days: float) -> None:
    """Set the modification time of a path and everything under it to ``days`` before NOW."""
    stamp = NOW - days * DAY
    for current, dirs, files in os.walk(path, topdown=False, followlinks=False):
        for name in [*dirs, *files]:
            os.utime(os.path.join(current, name), (stamp, stamp), follow_symlinks=False)
    os.utime(path, (stamp, stamp), follow_symlinks=False)


def entry(root: Path, name: str, *, days: float, files: int = 1) -> Path:
    """A directory entry of ``root`` holding ``files`` 4 KiB files, last changed ``days`` ago."""
    path = root / name
    path.mkdir(parents=True)
    for number in range(files):
        (path / f"f{number}").write_bytes(b"x" * 4096)
    age(path, days)
    return path


def scratch_class(root: Path, keep_days: float = 3, **fields: Any) -> dict[str, Any]:
    return {
        "name": "scratch-a",
        "kind": "lane_scratch",
        "root": str(root),
        "keep_days": keep_days,
        **fields,
    }


def precommit_class(root: Path, keep_days: float = 7, **fields: Any) -> dict[str, Any]:
    return {
        "name": "pc-store",
        "kind": "pre_commit_store",
        "root": str(root),
        "index_db": str(root / "db.db"),
        "keep_days": keep_days,
        **fields,
    }


LOADER_MODULE = "omnimarket.nodes.node_ledger_rows_loader_effect"


def loader_fields(**fields: Any) -> dict[str, Any]:
    """The overlay fields of the ledger rows loader a terminal guard runs, with the contract's module."""
    return {
        "argv": ["python", "-m", LOADER_MODULE],
        "reader": "host-retention",
        "window_hours": 720,
        "timeout_seconds": 5,
        **fields,
    }


def results_class(
    root: Path,
    keep_days: float = 7,
    *,
    terminal_keep_days: float = 7,
    lane_pattern: str = "(?P<lane>.+)",
    name: str = "receipts-a",
    loader: dict[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
    archive: bool = False,
) -> dict[str, Any]:
    """A lane_results age class held until its lanes go TERMINAL on the rolling work ledger.

    ``root`` must be a lane_results root leaf; the loader is the contract's ledger rows loader.
    ``receipt`` is the terminal guard's receipt evidence block; ``archive`` archives before removing.
    """
    terminal: dict[str, Any] = {
        "loader": loader if loader is not None else loader_fields(),
        "terminal_keep_days": terminal_keep_days,
        "lane_pattern": lane_pattern,
        "receipt": receipt
        if receipt is not None
        else {"root": str(root), "glob": "{lane}/*.json"},
    }
    class_fields: dict[str, Any] = {
        "name": name,
        "kind": "lane_results",
        "root": str(root),
        "keep_days": keep_days,
        "terminal": terminal,
    }
    if archive:
        class_fields["archive"] = True
    return class_fields


def _make_declared_buckets(uv_caches: Sequence[dict[str, Any]]) -> None:
    """Give an empty cache folder, one whose entries the fake archive port holds, its declared bucket folders.

    A real cache has them and the handler leaves out one that does not exist. A cache folder a test filled is left as it is.
    """
    for cache in uv_caches:
        root = Path(cache["path"])
        if not root.is_dir() or any(root.iterdir()):
            continue
        rules = (cache.get("cap"), cache.get("free_disk"))
        for bucket in (name for rule in rules if rule for name in rule["buckets"]):
            (root / bucket).mkdir(parents=True, exist_ok=True)


def overlay_file(tmp_path: Path, **host_fields: Any) -> str:
    _make_declared_buckets(host_fields.get("uv_caches", ()))
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump(
            {"hosts": [{"name": "pool-a", "docker_timeout_seconds": 5, **host_fields}]}
        )
    )
    return str(path)


def run(
    tmp_path: Path,
    host_fields: dict[str, Any],
    *,
    ports: HostRetentionPorts | None = None,
    refs: Any = None,
    dry_run: bool = False,
    classes: tuple[Any, ...] = (),
    lane_run_roots_only: bool = False,
    uid: int = UID,
) -> ModelHostRetentionResult:
    references = ProcessReferences() if refs is None else refs
    handler = HandlerHostRetention(
        now=lambda: NOW,
        references=lambda: None if references is UNREADABLE else references,
        ports=ports or make_ports(),
        uid=uid,
    )
    return handler.handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **host_fields),
            dry_run=dry_run,
            classes=classes,
            lane_run_roots_only=lane_run_roots_only,
        )
    )
