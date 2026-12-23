# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass: each open drift item past its bound becomes one lane queue line per cause key per window (OMN-24239).

The window record is a document of the queue's own store, keyed by cause, so a second pass over the same open item
on any host reads it and adds nothing. A line the queue's intake would refuse is named in the result and not
recorded, so a later pass tries it again. The queue and the intake check are injected.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol

from omnimarket.models.model_drift_open_item import ModelDriftOpenItem

from ..models.model_host_drift_lane_queue import (
    ModelDriftQueuedLine,
    ModelDriftQueueNotQueued,
    ModelDriftQueueOverlay,
    ModelHostDriftLaneQueueRequest,
    ModelHostDriftLaneQueueResult,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
#: Document key prefix of a cause's window record; no lane name starts with ``@``.
QUEUED_AT_PREFIX = "@drift-queued/"
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
_SLUG_CHARS = 60
_CELL_CHARS = 300


class ProtocolDriftLaneQueue(Protocol):
    def document(self, item: str) -> str | None: ...

    def put_document(self, item: str, text: str) -> None: ...

    def enqueue_documents(self, documents: Mapping[str, str]) -> int: ...


def cause_key_of(item: ModelDriftOpenItem) -> str:
    return f"host-drift:{item.host}:{item.key}"


def lane_name_of(cause_key: str, now: datetime) -> str:
    slug = _NOT_SLUG.sub("-", cause_key.lower()).strip("-")[:_SLUG_CHARS]
    digest = hashlib.sha256(cause_key.encode()).hexdigest()[:8]
    return f"drift-{slug}-{digest}-{now.astimezone(UTC):%Y%m%dT%H%MZ}"


def criterion_label_of(cause_key: str) -> str:
    """A label of the cause's own, so two causes queued on one ticket never claim the same criterion."""
    return f"AC{int(hashlib.sha256(cause_key.encode()).hexdigest()[:8], 16) % 90000 + 10000}"


def _cell(value: str) -> str:
    """One line of bounded text. A backslash is replaced because the queue reads ``\\n`` as a line break."""
    return " ".join(value.replace("\\", "/").split())[:_CELL_CHARS]


def render_line(
    item: ModelDriftOpenItem,
    lane: str,
    now: datetime,
    overlay: ModelDriftQueueOverlay,
) -> str:
    """The queue's tab separated line: lane, ticket, repo, host, pr, brief and model."""
    cause = _cell(cause_key_of(item))
    target = overlay.queue
    label = criterion_label_of(cause_key_of(item))
    brief = (
        f"Read at: {now.astimezone(UTC).strftime(_STAMP)}",
        "Host drift: an open item past its owner bound.",
        f"Cause key: {cause}",
        f"Host: {_cell(item.host)}",
        f"Item: {_cell(item.key)} ({_cell(item.kind)})",
        f"Verdict: {_cell(item.verdict)}",
        f"Declared: {_cell(item.declared)}",
        f"Observed: {_cell(item.observed)}",
        f"First seen: {item.first_seen_at}",
        "Find why the item drifted and fix the cause through a pull request in the repository that owns the "
        "declaration or the installer, then show the host drift check clear the item on that host. Cite "
        f"cause={cause} in your CLAIM, and end without a change when a live lane already covers that cause.",
        f"First step: append this criterion with onex ticket append-criteria {target.ticket} --label {label} "
        "--line-file <file holding the line>, unless the ticket already holds it:",
        f"- [ ] {label}: the open drift item {cause} is cleared -- falsifier: the host drift check still lists it",
        f"appends-criterion: {label}",
    )
    return "\t".join(
        (
            lane,
            target.ticket,
            target.repo,
            target.host,
            "-",
            "\\n".join(brief),
            target.model,
        )
    )


class HandlerHostDriftLaneQueue:
    """``handle(request) -> result`` over the injected lane queue and intake check."""

    def __init__(
        self,
        *,
        overlay: ModelDriftQueueOverlay,
        queue: ProtocolDriftLaneQueue,
        refusal_of: Callable[[str], str],
        clock: Callable[[], datetime],
    ) -> None:
        self._overlay = overlay
        self._queue = queue
        self._refusal_of = refusal_of
        self._clock = clock

    def handle(
        self, request: ModelHostDriftLaneQueueRequest
    ) -> ModelHostDriftLaneQueueResult:
        overlay, now = self._overlay, self._clock()
        bounds = overlay.bounds
        queued: list[ModelDriftQueuedLine] = []
        skipped: list[ModelDriftQueueNotQueued] = []
        refused: list[ModelDriftQueueNotQueued] = []
        seen: set[str] = set()
        for item in sorted(request.state.items, key=lambda x: (x.first_seen_at, x.key)):
            cause = cause_key_of(item)
            reason = self._skip_reason(item, cause, now, seen)
            seen.add(cause)
            if not reason and len(queued) >= bounds.max_lines_per_pass:
                reason = "pass-bound-reached"
            if reason:
                skipped.append(ModelDriftQueueNotQueued(cause_key=cause, reason=reason))
                continue
            lane = lane_name_of(cause, now)
            line = render_line(item, lane, now, overlay)
            if refusal := self._refusal_of(line):
                refused.append(
                    ModelDriftQueueNotQueued(cause_key=cause, reason=refusal)
                )
                continue
            if not request.dry_run:
                self._queue.enqueue_documents({lane: line})
                self._queue.put_document(
                    QUEUED_AT_PREFIX + cause, now.astimezone(UTC).strftime(_STAMP)
                )
            queued.append(ModelDriftQueuedLine(cause_key=cause, lane=lane))
        return ModelHostDriftLaneQueueResult(
            host=request.state.host,
            items_read=len(request.state.items),
            dry_run=request.dry_run,
            queued=tuple(queued),
            skipped=tuple(skipped),
            refused=tuple(refused),
        )

    def _skip_reason(
        self,
        item: ModelDriftOpenItem,
        cause: str,
        now: datetime,
        seen: set[str],
    ) -> str:
        overlay = self._overlay
        if item.kind in overlay.excluded_kinds or item.key in overlay.excluded_keys:
            return "excluded"
        if cause in seen:
            return "repeated-in-pass"
        first = datetime.strptime(item.first_seen_at, _STAMP).replace(tzinfo=UTC)
        if now - first < timedelta(hours=overlay.bounds.open_after_hours):
            return "below-open-bound"
        last = self._queue.document(QUEUED_AT_PREFIX + cause)
        if last is not None:
            then = datetime.strptime(last, _STAMP).replace(tzinfo=UTC)
            if now - then < timedelta(hours=overlay.bounds.window_hours):
                return "queued-inside-window"
        return ""
