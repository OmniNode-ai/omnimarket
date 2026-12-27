# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One floor projection publication as one record, or as size-bounded parts, and the one fold that reads it back (OMN-26167).

A publication that fits the producer's request limit keeps its one-record form. A larger one is cut into parts: each
carries the batch id, its index and the total, and a fragment of the payload's JSON text. A reader takes a parted
publication only when every part arrived; an incomplete one is unread, and no older publication stands in for it.

A publication of keyed ``rows`` also goes out as a change record: the rows that changed, the keys that were removed
and every other field of the payload. It names the digest of the payload it applies to and of the payload it makes, so
a reader that lacks an earlier record reads the publication as incomplete. A full copy goes out on the producer's
declared interval.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from pydantic import JsonValue, ValidationError

from omnimarket.models.floor_projection import ModelFloorProjectionEnvelope

logger = logging.getLogger(__name__)

FRAGMENT = "fragment"
ROWS = "rows"
REMOVED = "removed"
HEAD = "head"
# Stands in for the total while a part is sized, so no real total makes a record longer.
_TOTAL_PLACEHOLDER = 10**9
_BATCHES_HELD = 4


def max_record_bytes(headroom_bytes: int) -> int:
    """The producer's request limit as the bus config resolves it, less the envelope headroom."""
    limit = int(ModelKafkaEventBusConfig.default().max_request_size)
    if limit <= headroom_bytes:
        raise ValueError(
            f"the bus max_request_size {limit} leaves nothing over the envelope headroom {headroom_bytes}"
        )
    return limit - headroom_bytes


def _escaped_size(char: str) -> int:
    """Bytes one character takes inside a JSON string."""
    if char in '"\\\b\f\n\r\t':
        return 2
    if char < " ":
        return 6
    return len(char.encode("utf-8"))


def _record_size(envelope: ModelFloorProjectionEnvelope) -> int:
    return len(envelope.model_dump_json().encode("utf-8"))


def split_envelope(
    envelope: ModelFloorProjectionEnvelope, max_bytes: int
) -> tuple[ModelFloorProjectionEnvelope, ...]:
    """The records that carry ``envelope``, none with a value over ``max_bytes``."""
    if _record_size(envelope) <= max_bytes:
        return (envelope,)
    text = json.dumps(envelope.payload, ensure_ascii=False, separators=(",", ":"))
    batch_id = hashlib.sha256(envelope.model_dump_json().encode("utf-8")).hexdigest()

    def part(fragment: str, index: int, total: int) -> ModelFloorProjectionEnvelope:
        return ModelFloorProjectionEnvelope(
            projection_id=envelope.projection_id,
            as_of=envelope.as_of,
            producer=envelope.producer,
            payload={FRAGMENT: fragment},
            batch_id=batch_id,
            chunk_index=index,
            chunk_total=total,
        )

    room = max_bytes - _record_size(
        part("", _TOTAL_PLACEHOLDER - 1, _TOTAL_PLACEHOLDER)
    )
    fragments: list[str] = []
    start = used = 0
    for position, char in enumerate(text):
        size = _escaped_size(char)
        if size > room:
            raise ValueError(f"a record of {max_bytes} bytes cannot hold one part")
        if used + size > room:
            fragments.append(text[start:position])
            start, used = position, 0
        used += size
    fragments.append(text[start:])
    return tuple(
        part(fragment, index, len(fragments))
        for index, fragment in enumerate(fragments)
    )


def _join(
    parts: dict[int, ModelFloorProjectionEnvelope],
) -> ModelFloorProjectionEnvelope:
    first = parts[0]
    text = "".join(str(parts[i].payload[FRAGMENT]) for i in range(len(parts)))
    return ModelFloorProjectionEnvelope(
        projection_id=first.projection_id,
        as_of=first.as_of,
        producer=first.producer,
        payload=json.loads(text),
    )


def _assemble(
    parts: dict[int, ModelFloorProjectionEnvelope],
) -> tuple[ModelFloorProjectionEnvelope | None, str]:
    """The whole publication, or None and why it cannot be read."""
    sample = next(iter(parts.values()))
    total = sample.chunk_total or 0
    held = f"batch {(sample.batch_id or '')[:12]} as of {sample.as_of.isoformat()}"
    if set(parts) != set(range(total)):
        return None, f"{held} is incomplete: {len(parts)} of {total} parts"
    try:
        return _join(parts), ""
    except (ValueError, KeyError, ValidationError):
        return None, f"{held} is incomplete: its parts do not join into a payload"


def _digest(payload: dict[str, JsonValue]) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _apply(
    held: ModelFloorProjectionEnvelope, change: ModelFloorProjectionEnvelope
) -> ModelFloorProjectionEnvelope | None:
    """``held`` with ``change`` applied; None when the change does not apply to it or does not make what it says."""
    if change.follows != _digest(held.payload):
        return None
    rows, head = held.payload.get(ROWS), change.payload.get(HEAD)
    changed, removed = change.payload.get(ROWS), change.payload.get(REMOVED)
    if not (
        isinstance(rows, dict)
        and isinstance(head, dict)
        and isinstance(changed, dict)
        and isinstance(removed, list)
    ):
        return None
    gone = {str(key) for key in removed}
    kept = {key: row for key, row in rows.items() if key not in gone}
    payload: dict[str, JsonValue] = {**head, ROWS: {**kept, **changed}}
    if _digest(payload) != change.state:
        return None
    return ModelFloorProjectionEnvelope(
        projection_id=change.projection_id,
        as_of=change.as_of,
        producer=change.producer,
        payload=payload,
    )


@dataclass(frozen=True)
class FoldedPublication:
    """The newest publication of one projection on a topic.

    ``envelope`` is None when the topic holds none, or when the newest one is incomplete (``incomplete`` says so).
    ``unparsable`` counts records that are not envelopes, ``foreign`` those of another projection. ``full_as_of`` is
    the time of the full copy the publication was built from, and ``changes`` the number of change records applied to it.
    """

    envelope: ModelFloorProjectionEnvelope | None
    incomplete: str = ""
    unparsable: int = 0
    foreign: int = 0
    full_as_of: datetime | None = None
    changes: int = 0

    @property
    def skipped(self) -> int:
        return self.unparsable + self.foreign


def change_publication(
    envelope: ModelFloorProjectionEnvelope,
    held: FoldedPublication,
    *,
    full_copy_interval_s: int,
    max_bytes: int,
) -> ModelFloorProjectionEnvelope | None:
    """The change record that takes ``held`` to ``envelope``; None when a full copy has to go out instead.

    A full copy goes out when nothing whole is held, the interval since the held full copy has passed, the pass is
    older than the held one, or the change does not fit one record.
    """
    previous = held.envelope
    if previous is None or held.full_as_of is None:
        return None
    if envelope.as_of < previous.as_of:
        return None
    if envelope.as_of - held.full_as_of >= timedelta(seconds=full_copy_interval_s):
        return None
    before, after = previous.payload.get(ROWS), envelope.payload.get(ROWS)
    if not (isinstance(before, dict) and isinstance(after, dict)):
        return None
    record = ModelFloorProjectionEnvelope(
        projection_id=envelope.projection_id,
        as_of=envelope.as_of,
        producer=envelope.producer,
        payload={
            HEAD: {k: v for k, v in envelope.payload.items() if k != ROWS},
            ROWS: {k: v for k, v in after.items() if k not in before or before[k] != v},
            REMOVED: sorted(set(before) - set(after)),
        },
        follows=_digest(previous.payload),
        state=_digest(envelope.payload),
        change_seq=held.changes + 1,
    )
    return record if _record_size(record) <= max_bytes else None


def _with_changes(
    full: ModelFloorProjectionEnvelope,
    full_position: int,
    changes: list[tuple[int, ModelFloorProjectionEnvelope]],
) -> tuple[ModelFloorProjectionEnvelope | None, str, int]:
    """``full`` with every change that chains from it, or None and why the newest publication cannot be read."""
    head = full
    applied = 0
    pending = sorted(changes, key=lambda item: item[1].as_of)
    while True:
        for index, (_, change) in enumerate(pending):
            whole = _apply(head, change) if change.as_of >= head.as_of else None
            if whole is not None:
                head = whole
                applied += 1
                del pending[index]
                break
        else:
            break
    # A later change is unapplied, or one at the head's own time that arrived after the full copy and is further
    # along the chain than what was applied: both say an earlier record is missing.
    if any(
        change.as_of > head.as_of
        or (
            change.as_of == head.as_of
            and position > full_position
            and (change.change_seq or 0) > applied
        )
        for position, change in pending
    ):
        return (
            None,
            f"changes after {head.as_of.isoformat()} are incomplete: an earlier one is missing",
            applied,
        )
    return head, "", applied


def fold_publications(
    publications: Sequence[bytes], projection_id: str
) -> FoldedPublication:
    """The newest full copy by ``as_of`` (a later arrival wins a tie), assembled when it came in parts, with the
    change records that follow it applied."""
    unparsable = foreign = 0
    singles: list[tuple[int, ModelFloorProjectionEnvelope]] = []
    batches: dict[str, dict[int, ModelFloorProjectionEnvelope]] = {}
    arrived: dict[str, int] = {}
    changes: list[tuple[int, ModelFloorProjectionEnvelope]] = []
    for position, raw in enumerate(publications):
        try:
            envelope = ModelFloorProjectionEnvelope.model_validate_json(raw)
        except (ValueError, ValidationError):
            unparsable += 1
            continue
        if envelope.projection_id != projection_id:
            foreign += 1
        elif envelope.follows is not None:
            changes.append((position, envelope))
        elif envelope.batch_id is None or envelope.chunk_index is None:
            singles.append((position, envelope))
        else:
            batches.setdefault(envelope.batch_id, {})[envelope.chunk_index] = envelope
            arrived[envelope.batch_id] = position
    candidates: list[tuple[datetime, int, str, ModelFloorProjectionEnvelope | None]] = [
        (e.as_of, position, "", e) for position, e in singles
    ]
    candidates += [
        (next(iter(parts.values())).as_of, arrived[batch], batch, None)
        for batch, parts in batches.items()
    ]
    if not candidates:
        missing = "the changes are incomplete: no full copy is held" if changes else ""
        return FoldedPublication(None, missing, unparsable, foreign)
    _, full_position, batch, single = max(
        candidates, key=lambda item: (item[0], item[1])
    )
    full, reason = (single, "") if single is not None else _assemble(batches[batch])
    if full is None:
        return FoldedPublication(None, reason, unparsable, foreign)
    whole, reason, applied = _with_changes(full, full_position, changes)
    return FoldedPublication(whole, reason, unparsable, foreign, full.as_of, applied)


class EnvelopeAssembler:
    """The same fold for a consumer the bus hands one record at a time.

    Parts are held in memory until the last one arrives, and the newest whole publication of each projection is held
    for the change records that follow it. A restart drops both, so change records are not taken until the next full
    copy.
    """

    def __init__(self) -> None:
        self._batches: dict[
            tuple[str, str], dict[int, ModelFloorProjectionEnvelope]
        ] = {}
        self._held: dict[str, ModelFloorProjectionEnvelope] = {}

    def add(
        self, envelope: ModelFloorProjectionEnvelope
    ) -> tuple[ModelFloorProjectionEnvelope | None, str]:
        """The whole publication once every part is here, else None and what is missing."""
        if envelope.follows is not None:
            held = self._held.get(envelope.projection_id)
            whole = None if held is None else _apply(held, envelope)
            if whole is None:
                reason = (
                    f"change {envelope.change_seq} as of {envelope.as_of.isoformat()} is incomplete: "
                    "the publication it follows is not held"
                )
                logger.warning("%s", reason)
                return None, reason
            self._held[envelope.projection_id] = whole
            return whole, ""
        if envelope.batch_id is None or envelope.chunk_index is None:
            self._held[envelope.projection_id] = envelope
            return envelope, ""
        key = (envelope.projection_id, envelope.batch_id)
        parts = self._batches.setdefault(key, {})
        parts[envelope.chunk_index] = envelope
        whole, reason = _assemble(parts)
        if whole is not None:
            self._held[envelope.projection_id] = whole
            del self._batches[key]
        while len(self._batches) > _BATCHES_HELD:
            del self._batches[next(iter(self._batches))]
        return whole, reason


__all__ = [
    "EnvelopeAssembler",
    "FoldedPublication",
    "change_publication",
    "fold_publications",
    "max_record_bytes",
    "split_envelope",
]
