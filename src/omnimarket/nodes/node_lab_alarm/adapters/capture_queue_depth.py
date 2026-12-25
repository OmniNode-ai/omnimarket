# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook capture journal's live depth (OMN-26925): the records queued in ``hook_emit_journal`` now.

Counts the same ``*.json`` records the capture drainer's own health probe counts. A directory that cannot be
listed reads as None, not 0: the alarm row says the depth was unread rather than naming a count nobody measured.
"""

from __future__ import annotations

import os
from pathlib import Path

JOURNAL_DIRNAME = "hook_emit_journal"


def default_journal_dir() -> Path:
    """``ONEX_STATE_DIR``/hook_emit_journal, the capture hooks' own default beside ``$HOME``."""
    raw = os.environ.get("ONEX_STATE_DIR")
    base = Path(raw) if raw else Path.home() / ".onex_state"
    return base / JOURNAL_DIRNAME


class FileCaptureQueueDepth:
    def __init__(self, journal_dir: Path | None = None) -> None:
        self._journal = (
            journal_dir if journal_dir is not None else default_journal_dir()
        )

    def queued(self) -> int | None:
        try:
            return sum(
                1 for entry in self._journal.iterdir() if entry.suffix == ".json"
            )
        except OSError:
            return None


__all__ = ["JOURNAL_DIRNAME", "FileCaptureQueueDepth", "default_journal_dir"]
