# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's shared work queue and its one lease per work item.

Any lab host may run the fill, so the queue of work cannot be a file on one machine. It is held as rows of the fill's
own conditional store (``ProtocolFloorStateStore``; the shared table on a live deployment): one index row listing the
queued keys and one lease row per key. A lease is an insert-if-absent write (version 0 is "no row"), so of two placers
racing on one key exactly one write lands. A lease that is not completed lapses after ``lease_ttl_seconds`` and the
next placer takes it over with a conditional write on the version it read; a completed key is never leased again.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)

INDEX_KEY = "workqueue:index"
LEASE_PREFIX = "workqueue:lease:"
_MAX_ATTEMPTS = 50


class HandlerFloorFillWorkQueue:
    """Queue and lease operations over the shared conditional store; holds no state of its own."""

    def __init__(
        self,
        *,
        store: ProtocolFloorStateStore,
        now: Callable[[], datetime],
        lease_ttl_seconds: int,
    ) -> None:
        self._store = store
        self._now = now
        self._ttl = timedelta(seconds=lease_ttl_seconds)

    def _index(self) -> tuple[list[str], int]:
        read = self._store.load(INDEX_KEY)
        items = json.loads(read.payload) if read.payload else []
        return [str(i) for i in items], read.version

    def _lease_row(self, item: str) -> tuple[dict[str, Any] | None, int]:
        read = self._store.load(LEASE_PREFIX + item)
        return (json.loads(read.payload) if read.payload else None), read.version

    def enqueue(self, items: Iterable[str]) -> int:
        """Add keys not yet queued; answers how many were new. Re-importing the same keys adds nothing."""
        wanted = list(dict.fromkeys(i for i in items if i))
        for _ in range(_MAX_ATTEMPTS):
            held, version = self._index()
            new = [i for i in wanted if i not in held]
            if not new:
                return 0
            if self._store.compare_and_set(
                INDEX_KEY, version, version + 1, json.dumps(held + new)
            ):
                return len(new)
        raise RuntimeError("queue-index-contended")

    def import_file(self, path: str) -> int:
        """Move a queue file (one key per line; blank lines and ``#`` lines skipped) into the shared store."""
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        return self.enqueue(
            line.strip()
            for line in lines
            if line.strip() and not line.strip().startswith("#")
        )

    def pending(self) -> tuple[str, ...]:
        """The queued keys not yet completed, in queue order."""
        held, _ = self._index()
        return tuple(
            item
            for item in held
            if (self._lease_row(item)[0] or {}).get("state") != "done"
        )

    def lease(self, item: str, placer: str) -> bool:
        """Take the one lease of ``item`` for ``placer``; False when another holds it live or it is completed."""
        row, version = self._lease_row(item)
        now = self._now()
        if row is not None:
            if row.get("state") == "done":
                return False
            if datetime.fromisoformat(str(row["expires_at"])) > now:
                return False
        payload = json.dumps(
            {
                "holder": placer,
                "state": "leased",
                "expires_at": (now + self._ttl).astimezone(UTC).isoformat(),
            }
        )
        return self._store.compare_and_set(
            LEASE_PREFIX + item, version, version + 1, payload
        )

    def complete(self, item: str, placer: str) -> bool:
        """Mark ``item`` placed; only the current holder may, so a placer that lost its lease cannot."""
        row, version = self._lease_row(item)
        if row is None or row.get("state") != "leased" or row.get("holder") != placer:
            return False
        payload = json.dumps({"holder": placer, "state": "done"})
        return self._store.compare_and_set(
            LEASE_PREFIX + item, version, version + 1, payload
        )


def lease_next(
    queue: HandlerFloorFillWorkQueue, placer: str, wanted: int
) -> Sequence[str]:
    """Lease up to ``wanted`` pending keys for ``placer``, in queue order; the keys it won."""
    won: list[str] = []
    for item in queue.pending():
        if len(won) >= wanted:
            break
        if queue.lease(item, placer):
            won.append(item)
    return tuple(won)


__all__: list[str] = ["HandlerFloorFillWorkQueue", "lease_next"]
