# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab forwarder's disk spool (OMN-27000 phase 2).

``held/`` keeps every matching hook event the forwarder read from the lab broker, value unchanged, under
``<partition>-<offset>.json`` (so names sort in broker order and a re-read writes the same file).
``outbox/`` is a hook cloud spool (the sender's own reader, ``CloudSpool``) holding what the route released
to the door; a record leaves it only on the door's confirmation. ``offsets.json`` is the next broker offset
of each partition, written after the records it covers are on disk, so a forwarder killed between the two
reads them again and loses nothing. ``state.json`` keeps when the forwarder last read the route ``via-lab``.

``ClaimingSpool`` is one sender lane's view of the outbox: a record it hands out is claimed until the lane
releases it, so lanes posting side by side never post the same record twice (OMN-28013).
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
)

HELD_DIRNAME = "held"
OUTBOX_DIRNAME = "outbox"
OFFSETS_FILENAME = "offsets.json"
STATE_FILENAME = "state.json"


def _fsync(path: Path) -> None:
    """``fsync`` a file or folder. One moved or removed since is passed over: the folder's flush records that."""
    with contextlib.suppress(FileNotFoundError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    _fsync(tmp)
    tmp.replace(path)


class OutboxClaims:
    """The record names the sender lanes of one tick hold."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.names: set[str] = set()


class ClaimingSpool(CloudSpool):
    """One lane's view of a spool: it hands out only records no other lane holds."""

    def __init__(self, directory: Path, claims: OutboxClaims) -> None:
        super().__init__(directory)
        self._claims = claims
        self._mine: set[str] = set()

    def pending(self, limit: int) -> list[Path]:
        listed = super().pending(limit=10**9)
        with self._claims.lock:
            free = [p for p in listed if p.name not in self._claims.names][:limit]
            names = {p.name for p in free}
            self._claims.names |= names
            self._mine |= names
        return free

    def release(self) -> None:
        """Give back every record this lane holds; those still on disk can be handed out again."""
        with self._claims.lock:
            self._claims.names -= self._mine
            self._mine = set()


class ForwardSpool:
    """The held records, the outbox, the broker offsets and the route state of one forwarder."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.held_dir = directory / HELD_DIRNAME
        self.outbox = CloudSpool(directory / OUTBOX_DIRNAME)
        self._written: list[Path] = []

    def ensure(self) -> None:
        self.held_dir.mkdir(parents=True, exist_ok=True)
        self.outbox.directory.mkdir(parents=True, exist_ok=True)

    def hold(self, partition: int, offset: int, value: bytes) -> Path:
        path = self.held_dir / f"{partition:04d}-{offset:020d}.json"
        # No flush here: one between every two writes cost 82 s for 3,000 records (OMN-28013). ``sync`` flushes
        # them together, and the caller saves the offsets only after it.
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_bytes(value)
        self._written.append(tmp.replace(path))
        return path

    def held(self) -> list[Path]:
        return sorted(
            path
            for path in self.held_dir.glob("*.json")
            if path.is_file() and not path.name.startswith(".")
        )

    def release(self, record: Path) -> None:
        """Move a held record into the outbox, under the same name."""
        self._written.append(record.replace(self.outbox.directory / record.name))

    def prune(self, record: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            record.unlink()

    def requeue_parked(self, fits: Callable[[bytes], bool]) -> int:
        """Move records parked as too large back to the outbox, unchanged, once ``fits`` says they can be sent."""
        moved = 0
        for reason_path in sorted(self.outbox.parked_dir.glob("*.reason.json")):
            record = reason_path.with_name(
                reason_path.name.removesuffix(".reason.json")
            )
            try:
                reason = json.loads(reason_path.read_text(encoding="utf-8"))["reason"]
                raw = record.read_bytes()
            except (OSError, ValueError, KeyError):
                continue
            if not str(reason).startswith("too large") or not fits(raw):
                continue
            record.replace(self.outbox.directory / record.name)
            reason_path.unlink()
            moved += 1
        return moved

    def sync(self) -> None:
        """Put the records written or moved since the last call on disk, with the folders that name them.

        Each is flushed by its own ``fsync``, never the whole file system (OMN-28013). The files go first,
        several at a time so the file system can commit them together. A failed flush is raised, so a caller
        never records progress over a write that did not reach the disk.
        """
        with ThreadPoolExecutor() as pool:
            list(pool.map(_fsync, self._written))
        for folder in (
            self.outbox.directory,
            self.held_dir,
            self.directory,
            self.directory.parent,
        ):
            _fsync(folder)
        self._written.clear()

    def read_offsets(self, topic: str) -> dict[int, int] | None:
        path = self.directory / OFFSETS_FILENAME
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if document.get("topic") != topic:
            return None
        return {int(p): int(o) for p, o in document.get("partitions", {}).items()}

    def write_offsets(self, topic: str, offsets: dict[int, int]) -> None:
        document = {
            "topic": topic,
            "partitions": {str(p): o for p, o in sorted(offsets.items())},
        }
        _write_atomic(
            self.directory / OFFSETS_FILENAME,
            (json.dumps(document, sort_keys=True) + "\n").encode(),
        )

    def via_lab_until(self) -> float | None:
        try:
            document = json.loads(
                (self.directory / STATE_FILENAME).read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            return None
        value = document.get("via_lab_until")
        return float(value) if isinstance(value, int | float) else None

    def mark_via_lab(self, at: float) -> None:
        _write_atomic(
            self.directory / STATE_FILENAME,
            (json.dumps({"via_lab_until": at}, sort_keys=True) + "\n").encode(),
        )


__all__ = ["ClaimingSpool", "ForwardSpool", "OutboxClaims"]
