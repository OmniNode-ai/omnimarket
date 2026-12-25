# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket closer's candidate ids, read from the PR watcher's recorded merges (OMN-26878).

``WatcherMergeIndex`` answers ``contract_ids`` from the ``merges`` map of the watcher
state file: every merge inside the lookback whose title carries an OMN id, deduped by
ticket. A ticket whose change merged after its lane ended is listed because the
watcher recorded the merge, whatever any lane wrote about itself. A state that cannot be
read as current gives an empty set, which the candidate source reads as unread, never as
"nothing merged".
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    read_watcher_state,
)

_ID = re.compile(r"(?<![0-9])(OMN-[0-9]+)(?![0-9])")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


class WatcherMergeIndex:
    """Ticket ids named by the watcher's merges within ``lookback``."""

    def __init__(
        self,
        state_path: Path,
        scope: ModelCloseoutScopeOverlay,
        clock: Callable[[], datetime],
        *,
        lookback: timedelta = timedelta(days=3),
    ) -> None:
        self._state_path = state_path
        self._scope = scope
        self._clock = clock
        self._lookback = lookback

    def contract_ids(self) -> frozenset[str]:
        now = self._clock()
        state, _ = read_watcher_state(self._state_path, now, self._scope)
        if state is None:
            return frozenset()
        merges = state.get("merges")
        if not isinstance(merges, dict):
            return frozenset()
        floor = now - self._lookback
        found: set[str] = set()
        for record in merges.values():
            if not isinstance(record, dict):
                continue
            try:
                merged_at = datetime.strptime(
                    str(record.get("merged_at")), _STAMP
                ).replace(tzinfo=UTC)
            except ValueError:
                continue
            if merged_at < floor:
                continue
            found.update(_ID.findall(str(record.get("title", ""))))
        return frozenset(found)
