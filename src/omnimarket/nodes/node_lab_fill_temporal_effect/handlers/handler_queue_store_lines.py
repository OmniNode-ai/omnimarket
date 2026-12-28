# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Store queue lines; a newer line for a job retires the older waiting copy of it (OMN-28167).

A dispatcher loads a job again under a new lane name, ``q-<job>-<HHMM...>``. Two lines are one job when their ticket,
repository, pull request cell, delivers list and lane name before the time stamp are all equal. A name of another shape
carries no job, so nothing retires it. Only a line stored for the first time retires others; of two copies in one load
the later one stays. A leased or finished line is left as it is.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_store_lines import (
    ModelQueueRetiredLine,
    ModelQueueStoredLines,
    ModelQueueStoreLines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_store import (
    ProtocolQueueStore,
)

_STAMPED_NAME = re.compile(r"(q-.+?)-\d{4}[a-z0-9]*")
#: Row states of a line no newer copy retires: a placer has it, it is finished, or it already ended.
_KEPT_STATES = ("leased", "done", "refused")


class HandlerQueueStoreLines:
    """The queue's one store step of a load."""

    def __init__(
        self,
        *,
        queue: ProtocolQueueStore,
        delivers_of: Callable[[str], tuple[str, ...]],
        loaded_at_prefix: str,
        delivers_prefix: str,
        on_retired: Callable[[str, str, str], None],
    ) -> None:
        self._queue = queue
        self._delivers_of = delivers_of
        self._loaded_at_prefix = loaded_at_prefix
        self._delivers_prefix = delivers_prefix
        self._on_retired = on_retired

    def handle(self, request: ModelQueueStoreLines) -> ModelQueueStoredLines:
        before = self._queue.documents()
        added = self._queue.enqueue_documents(
            request.lines,
            held=request.held,
            hold_reason=request.hold_reason,
            held_until=request.held_until,
        )
        for lane in request.lines:
            self._queue.put_document(self._loaded_at_prefix + lane, request.loaded_at)
            cells = (self._queue.document(lane) or "").split("\t")
            brief = cells[5].replace("\\n", "\n") if len(cells) > 5 else ""
            self._queue.put_document(
                self._delivers_prefix + lane,
                json.dumps(list(self._delivers_of(brief))),
            )
        new = [lane for lane in request.lines if lane not in before]
        retired = self._retire(new, f"queue-load-{request.loaded_at}")
        for each in retired:
            self._on_retired(each.lane, each.ticket, each.reason)
        return ModelQueueStoredLines(
            added=added,
            stored_names=tuple(
                lane for lane in request.lines if self._queue.document(lane) is not None
            ),
            retired=retired,
        )

    def _job(self, lane: str) -> tuple[str, str, str, str, frozenset[str]] | None:
        """What the stored line ``lane`` is a copy of, or None when it cannot be told."""
        name = _STAMPED_NAME.fullmatch(lane)
        cells = (self._queue.document(lane) or "").split("\t")
        delivers = self._queue.document(self._delivers_prefix + lane)
        if name is None or len(cells) < 6 or delivers is None:
            return None
        return name[1], cells[1], cells[2], cells[4], frozenset(json.loads(delivers))

    def _retire(
        self, newer: list[str], placer: str
    ) -> tuple[ModelQueueRetiredLine, ...]:
        if not newer:
            return ()
        rows = self._queue.rows()
        jobs = {lane: self._job(lane) for lane in rows}
        retired: dict[str, ModelQueueRetiredLine] = {}
        later = set(newer)
        for lane in newer:
            later.discard(lane)
            job = jobs.get(lane)
            if job is None or lane in retired:
                continue
            for older, row in rows.items():
                if (
                    older == lane
                    or older in later
                    or older in retired
                    or jobs[older] != job
                    or row.get("state") in _KEPT_STATES
                ):
                    continue
                reason = f"retired: newer copy {lane} of the same job was loaded"
                if self._queue.retire(older, placer, reason):
                    retired[older] = ModelQueueRetiredLine(
                        lane=older, ticket=job[1], newer=lane, reason=reason
                    )
        return tuple(retired.values())


__all__: list[str] = ["HandlerQueueStoreLines"]
