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
    """The reader side of one spool directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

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

    def pending(self, limit: int) -> list[Path]:
        """The oldest ``limit`` records, oldest first. A missing directory holds none."""
        try:
            names = sorted(
                entry.name
                for entry in os.scandir(self.directory)
                if entry.is_file()
                and entry.name.endswith(".json")
                and not entry.name.startswith(".")
            )
        except FileNotFoundError:
            return []
        return [self.directory / name for name in names[:limit]]

    def depth(self) -> int:
        return len(self.pending(limit=10**9))

    def remove(self, record: Path) -> None:
        """Delete a record the door confirmed. Idempotent."""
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
        return target


__all__ = [
    "CLOUD_SPOOL_ACCEPTING",
    "CLOUD_SPOOL_DIRNAME",
    "CLOUD_SPOOL_ENV",
    "PARKED_DIRNAME",
    "CloudSpool",
    "default_spool_dir",
]
