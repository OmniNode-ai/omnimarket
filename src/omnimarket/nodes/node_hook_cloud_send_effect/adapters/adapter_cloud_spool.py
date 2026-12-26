# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cloud spool on disk: the directory the hook journal links every hook event into (OMN-27000).

The writer is the omniclaude hook journal (``hook_emit_journal.append``): while ``.accepting`` is in the
spool, each ``hook.event`` record it journals is hard-linked here under the journal's own file name
(``<nanosecond sequence>_<uuid>.json``), so the names sort oldest first. This adapter is the reader side:
list the oldest records, remove one only after the door confirmed it, and park a record the door
refused by name in ``parked/`` with its reason, where it stays on disk and out of the drain.

The directory and marker names are the hook journal's (``CLOUD_SPOOL_ENV``, ``CLOUD_SPOOL_DIRNAME``,
``CLOUD_SPOOL_ACCEPTING`` in omniclaude ``plugins/onex/hooks/lib/hook_emit_journal.py``).
"""

from __future__ import annotations

import contextlib
import json
import os
from collections import deque
from collections.abc import Mapping
from pathlib import Path

CLOUD_SPOOL_ENV = "ONEX_HOOK_CLOUD_SPOOL_DIR"
CLOUD_SPOOL_DIRNAME = "hook_cloud_spool"
CLOUD_SPOOL_ACCEPTING = ".accepting"
PARKED_DIRNAME = "parked"


def default_spool_dir(environ: Mapping[str, str]) -> Path:
    """``ONEX_HOOK_CLOUD_SPOOL_DIR``, else beside the hook journal under ``ONEX_STATE_DIR``."""
    override = environ.get(CLOUD_SPOOL_ENV)
    if override:
        return Path(override)
    state_dir = environ.get("ONEX_STATE_DIR")
    if not state_dir:
        raise RuntimeError(
            f"neither {CLOUD_SPOOL_ENV} nor ONEX_STATE_DIR names the cloud spool"
        )
    return Path(state_dir) / CLOUD_SPOOL_DIRNAME


class CloudSpool:
    """The reader side of one spool directory.

    Listing a spool of hundreds of thousands of records costs seconds (measured 2026-12-21: 4 to 19 s for
    607,000 files), and a drain cycle used to list it twice (``pending`` then ``depth`` for the status),
    which held a drain to about 50 records a minute. With ``cache_listing`` the oldest-first listing is made
    once and served in slices: a record this reader removed or parked leaves the listing, a retry sees the
    same slice, and a listing too short to fill a slice is made again, which also picks up records the
    journal linked in meanwhile (their names sort after every listed one).
    """

    def __init__(self, directory: Path, *, cache_listing: bool = False) -> None:
        self.directory = directory
        self._cache_listing = cache_listing
        self._listing: deque[str] = deque()
        self._listed = False
        self._gone: set[str] = set()

    @property
    def parked_dir(self) -> Path:
        return self.directory / PARKED_DIRNAME

    def set_accepting(self, route: str) -> None:
        """Keep the marker the hook journal tests before it links a record here."""
        self.directory.mkdir(parents=True, exist_ok=True)
        marker = self.directory / CLOUD_SPOOL_ACCEPTING
        if not marker.exists() or marker.read_text(encoding="utf-8").strip() != route:
            tmp = self.directory / f"{CLOUD_SPOOL_ACCEPTING}.tmp"
            tmp.write_text(route + "\n", encoding="utf-8")
            tmp.replace(marker)

    def clear_accepting(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            (self.directory / CLOUD_SPOOL_ACCEPTING).unlink()

    def accepting(self) -> bool:
        return (self.directory / CLOUD_SPOOL_ACCEPTING).exists()

    def _scan(self) -> list[str]:
        try:
            return sorted(
                entry.name
                for entry in os.scandir(self.directory)
                if entry.is_file()
                and entry.name.endswith(".json")
                and not entry.name.startswith(".")
            )
        except FileNotFoundError:
            return []

    def _relist(self) -> None:
        self._listing = deque(self._scan())
        self._listed = True
        self._gone.clear()

    def _trim(self) -> None:
        """Drop the removed or parked names off the front of the listing."""
        while self._listing and self._listing[0] in self._gone:
            self._gone.discard(self._listing.popleft())

    def pending(self, limit: int) -> list[Path]:
        """The oldest ``limit`` records, oldest first. A missing directory holds none."""
        if not self._cache_listing:
            return [self.directory / name for name in self._scan()[:limit]]
        self._trim()
        if not self._listed or len(self._listing) - len(self._gone) < limit:
            self._relist()
        names: list[str] = []
        for name in self._listing:
            if name in self._gone:
                continue
            names.append(name)
            if len(names) == limit:
                break
        return [self.directory / name for name in names]

    def depth(self, *, fresh: bool = False) -> int:
        """Records in the spool; with a cached listing, the listing's live count unless ``fresh``."""
        if self._cache_listing and self._listed and not fresh:
            return len(self._listing) - len(self._gone)
        if self._cache_listing:
            self._relist()
            return len(self._listing)
        return len(self._scan())

    def remove(self, record: Path) -> None:
        """Delete a record the door confirmed. Idempotent."""
        if self._cache_listing:
            self._gone.add(record.name)
        with contextlib.suppress(FileNotFoundError):
            record.unlink()

    def park(self, record: Path, reason: str) -> Path:
        """Move a record the door refused by name out of the drain, with its reason beside it."""
        self.parked_dir.mkdir(parents=True, exist_ok=True)
        target = self.parked_dir / record.name
        (self.parked_dir / f"{record.name}.reason.json").write_text(
            json.dumps({"reason": reason}, sort_keys=True) + "\n", encoding="utf-8"
        )
        record.replace(target)
        if self._cache_listing:
            self._gone.add(record.name)
        return target


__all__ = [
    "CLOUD_SPOOL_ACCEPTING",
    "CLOUD_SPOOL_DIRNAME",
    "CLOUD_SPOOL_ENV",
    "PARKED_DIRNAME",
    "CloudSpool",
    "default_spool_dir",
]
