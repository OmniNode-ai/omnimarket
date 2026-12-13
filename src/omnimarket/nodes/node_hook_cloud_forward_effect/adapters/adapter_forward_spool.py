# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab forwarder's disk spool (OMN-27000 phase 2).

``held/`` keeps every matching hook event the forwarder read from the lab broker, value unchanged, under
``<partition>-<offset>.json`` (so names sort in broker order and a re-read writes the same file).
``outbox/`` is a hook cloud spool (the sender's own reader, ``CloudSpool``) holding what the route released
to the door; a record leaves it only on the door's confirmation. ``offsets.json`` is the next broker offset
of each partition, written after the records it covers are on disk, so a forwarder killed between the two
reads them again and loses nothing. ``state.json`` keeps when the forwarder last read the route ``via-lab``.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
)

HELD_DIRNAME = "held"
OUTBOX_DIRNAME = "outbox"
OFFSETS_FILENAME = "offsets.json"
STATE_FILENAME = "state.json"


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


def _fsync_dir(directory: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class ForwardSpool:
    """The held records, the outbox, the broker offsets and the route state of one forwarder."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.held_dir = directory / HELD_DIRNAME
        self.outbox = CloudSpool(directory / OUTBOX_DIRNAME)

    def ensure(self) -> None:
        self.held_dir.mkdir(parents=True, exist_ok=True)
        self.outbox.directory.mkdir(parents=True, exist_ok=True)

    def hold(self, partition: int, offset: int, value: bytes) -> Path:
        path = self.held_dir / f"{partition:04d}-{offset:020d}.json"
        _write_atomic(path, value)
        return path

    def held(self) -> list[Path]:
        try:
            names = sorted(
                entry.name
                for entry in os.scandir(self.held_dir)
                if entry.is_file()
                and entry.name.endswith(".json")
                and not entry.name.startswith(".")
            )
        except FileNotFoundError:
            return []
        return [self.held_dir / name for name in names]

    def release(self, record: Path) -> None:
        """Move a held record into the outbox, under the same name."""
        record.replace(self.outbox.directory / record.name)

    def prune(self, record: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            record.unlink()

    def sync(self) -> None:
        _fsync_dir(self.held_dir)
        _fsync_dir(self.outbox.directory)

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


__all__ = ["ForwardSpool"]
