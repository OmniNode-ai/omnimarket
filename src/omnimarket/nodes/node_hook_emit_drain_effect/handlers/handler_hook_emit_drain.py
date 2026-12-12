# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Drain the hook journal by priority class, one record at a time (OMN-27480).

One cycle reads every pending journal record, orders them by class priority then journal order, and tries each on its
own: a record that cannot go gets a not-before time and the walk moves on, so a failing record never holds the ones
behind it. A record is quarantined only after ``quarantine_after_failures`` failures and only when a record of another
event type was confirmed published in the same cycle, because a publish that succeeds is the only proof the broker answers
(a count alone would dead-letter a whole backlog during an outage).

Ports are injected, so the handler holds no broker client, no clock and no directory layout: ``publish`` is
``node_event_emit_effect``'s handler behind a raise-on-failure adapter, ``append_rows`` is the ledger append and
``queue_rows`` is the durable append outbox that takes a row the append could not deliver.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from omnimarket.models.work_ledger_append.model_work_ledger_append import (
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_hook_emit_drain_effect.models import (
    ModelHookDrainAttemptState,
    ModelHookDrainPolicy,
    ModelHookDrainRequest,
    ModelHookDrainResult,
    ModelHookJournalRecord,
    ModelHookRecordAttempt,
    ModelHookRecordClass,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import (  # type: ignore[attr-defined,unused-ignore]
        ProtocolHookJournal,
    )

_MAX_PARTS_WIDTH = 6


def _classify(
    policy: ModelHookDrainPolicy, event_type: str
) -> ModelHookRecordClass | None:
    wildcard: ModelHookRecordClass | None = None
    for cls in sorted(policy.record_classes, key=lambda c: c.priority):
        if event_type in cls.event_types:
            return cls
        if "*" in cls.event_types and wildcard is None:
            wildcard = cls
    return wildcard


def _render(
    policy: ModelHookDrainPolicy,
    record: ModelHookJournalRecord,
    n: object,
    m: object,
    text: str,
) -> str:
    cfg = policy.ledger_append
    return cfg.row_template.format(
        lane=cfg.lane,
        kind=cfg.kind,
        session_id=record.payload.get(cfg.session_field, ""),
        said_at=record.queued_at.isoformat(),
        prompt_id=record.event_id,
        n=n,
        m=m,
        text=text,
    )


def split_prompt(
    policy: ModelHookDrainPolicy, record: ModelHookJournalRecord
) -> list[str]:
    """The rendered rows of one prompt, each at most ``row_cap_chars``; part n of m, never cut."""
    text = str(record.payload.get(policy.ledger_append.text_field, ""))
    cap = policy.ledger_append.row_cap_chars
    widest = "9" * _MAX_PARTS_WIDTH
    room = cap - len(_render(policy, record, widest, widest, ""))
    if room < 1:
        raise ValueError("row_cap_chars leaves no room for text beside the template")
    chunks = [text[i : i + room] for i in range(0, len(text), room)] or [""]
    return [
        _render(policy, record, n, len(chunks), chunk)
        for n, chunk in enumerate(chunks, start=1)
    ]


def _parse(raw: object) -> ModelHookJournalRecord:
    return ModelHookJournalRecord.model_validate(raw)


class HandlerHookEmitDrain:
    def __init__(
        self,
        *,
        journal: ProtocolHookJournal,
        publish: Callable[[ModelHookJournalRecord], None],
        append_rows: Callable[[ModelWorkLedgerAppendRequest], None],
        queue_rows: Callable[[ModelWorkLedgerAppendRequest], None],
    ) -> None:
        self._journal = journal
        self._publish = publish
        self._append_rows = append_rows
        self._queue_rows = queue_rows

    def _sink_ledger(
        self, request: ModelHookDrainRequest, record: ModelHookJournalRecord
    ) -> tuple[int, int]:
        """Append every part of one prompt; a part the append refuses goes to the outbox. Returns (appended, queued)."""
        cfg = request.policy.ledger_append
        appended = queued = 0
        for n, row in enumerate(split_prompt(request.policy, record), start=1):
            part = ModelWorkLedgerAppendRequest(
                request_id=uuid.uuid5(uuid.NAMESPACE_URL, f"{record.event_id}:{n}"),
                rows=row,
                requested_by_lane=cfg.requested_by_lane,
                requesting_host=cfg.requesting_host,
                requested_at=request.now,
            )
            try:
                self._append_rows(part)
                appended += 1
            except Exception:
                self._queue_rows(part)
                queued += 1
        return appended, queued

    def handle(self, request: ModelHookDrainRequest) -> ModelHookDrainResult:
        policy = request.policy
        now = request.now
        records = [_parse(raw) for raw in self._journal.list_pending()]
        classed = [(r, _classify(policy, r.event_type)) for r in records]
        ordered = sorted(
            ((r, c) for r, c in classed if c is not None),
            key=lambda pair: pair[1].priority,
        )
        previous = request.attempt_state.attempts
        attempts: dict[str, ModelHookRecordAttempt] = {}
        published: dict[str, int] = {}
        queued: dict[str, int] = {}
        failed: dict[str, int] = {}
        quarantined: dict[str, int] = {}
        failed_here: list[tuple[ModelHookJournalRecord, ModelHookRecordClass]] = []
        published_types: set[str] = set()
        rows_written = 0
        tried = 0

        def bump(table: dict[str, int], name: str) -> None:
            table[name] = table.get(name, 0) + 1

        for record, cls in ordered:
            prior = previous.get(record.event_id)
            if prior is not None and prior.not_before > now:
                attempts[record.event_id] = prior
                continue
            if tried >= policy.batch_limit:
                if prior is not None:
                    attempts[record.event_id] = prior
                continue
            tried += 1
            try:
                if cls.sink == "ledger_append":
                    appended, parked = self._sink_ledger(request, record)
                    rows_written += appended
                    bump(queued if parked else published, cls.name)
                    if not parked:
                        published_types.add(record.event_type)
                else:
                    self._publish(record)
                    bump(published, cls.name)
                    published_types.add(record.event_type)
            except Exception:
                count = (prior.failures if prior else 0) + 1
                attempts[record.event_id] = ModelHookRecordAttempt(
                    failures=count,
                    not_before=now + timedelta(seconds=policy.backoff_seconds),
                )
                bump(failed, cls.name)
                failed_here.append((record, cls))
                continue
            self._journal.ack(record.event_id)

        for record, cls in failed_here:
            attempt = attempts[record.event_id]
            if attempt.failures < policy.quarantine_after_failures:
                continue
            peer = any(kind != record.event_type for kind in published_types)
            if policy.quarantine_requires_peer_publish and not peer:
                continue
            self._journal.quarantine(
                record.event_id,
                f"failed {attempt.failures} publishes while a record of another class published",
            )
            del attempts[record.event_id]
            failed[cls.name] -= 1
            bump(quarantined, cls.name)

        remaining = [_parse(raw) for raw in self._journal.list_pending()]
        pending: dict[str, int] = {}
        for left in remaining:
            left_cls = _classify(policy, left.event_type)
            if left_cls is not None:
                bump(pending, left_cls.name)
        oldest: datetime | None = min((r.queued_at for r in remaining), default=None)
        live = {r.event_id for r in remaining}
        result = ModelHookDrainResult(
            published=published,
            queued=queued,
            failed=failed,
            quarantined=quarantined,
            pending=pending,
            ledger_rows_written=rows_written,
            oldest_queued_at=oldest,
            attempt_state=ModelHookDrainAttemptState(
                attempts={k: v for k, v in attempts.items() if k in live}
            ),
        )
        self._journal.record_status(
            {
                "published": dict(published),
                "queued": dict(queued),
                "failed": dict(failed),
                "quarantined": dict(quarantined),
                "pending": dict(pending),
                "ledger_rows_written": rows_written,
                "oldest_queued_at": oldest.isoformat() if oldest else None,
            }
        )
        return result
