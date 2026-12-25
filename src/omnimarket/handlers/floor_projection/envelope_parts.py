# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One floor projection publication as one record, or as size-bounded parts, and the one fold that reads it back (OMN-26167).

A publication that fits the producer's request limit keeps its one-record form. A larger one is cut into parts: each
carries the batch id, its index and the total, and a fragment of the payload's JSON text. A reader takes a parted
publication only when every part arrived; an incomplete one is unread, and no older publication stands in for it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from pydantic import ValidationError

from omnimarket.models.floor_projection import ModelFloorProjectionEnvelope

FRAGMENT = "fragment"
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


@dataclass(frozen=True)
class FoldedPublication:
    """The newest publication of one projection on a topic.

    ``envelope`` is None when the topic holds none, or when the newest one is incomplete (``incomplete`` says so).
    ``unparsable`` counts records that are not envelopes, ``foreign`` those of another projection.
    """

    envelope: ModelFloorProjectionEnvelope | None
    incomplete: str = ""
    unparsable: int = 0
    foreign: int = 0

    @property
    def skipped(self) -> int:
        return self.unparsable + self.foreign


def fold_publications(
    publications: Sequence[bytes], projection_id: str
) -> FoldedPublication:
    """The newest publication by ``as_of`` (a later arrival wins a tie), assembled when it came in parts."""
    unparsable = foreign = 0
    singles: list[tuple[int, ModelFloorProjectionEnvelope]] = []
    batches: dict[str, dict[int, ModelFloorProjectionEnvelope]] = {}
    arrived: dict[str, int] = {}
    for position, raw in enumerate(publications):
        try:
            envelope = ModelFloorProjectionEnvelope.model_validate_json(raw)
        except (ValueError, ValidationError):
            unparsable += 1
            continue
        if envelope.projection_id != projection_id:
            foreign += 1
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
        return FoldedPublication(None, "", unparsable, foreign)
    _, _, batch, single = max(candidates, key=lambda item: (item[0], item[1]))
    if single is not None:
        return FoldedPublication(single, "", unparsable, foreign)
    whole, reason = _assemble(batches[batch])
    return FoldedPublication(whole, reason, unparsable, foreign)


class EnvelopeAssembler:
    """The same fold for a consumer the bus hands one record at a time.

    Parts are held in memory until the last one arrives. A restart drops them, so that publication is never taken and
    the next one is.
    """

    def __init__(self) -> None:
        self._batches: dict[
            tuple[str, str], dict[int, ModelFloorProjectionEnvelope]
        ] = {}

    def add(
        self, envelope: ModelFloorProjectionEnvelope
    ) -> tuple[ModelFloorProjectionEnvelope | None, str]:
        """The whole publication once every part is here, else None and what is missing."""
        if envelope.batch_id is None or envelope.chunk_index is None:
            return envelope, ""
        key = (envelope.projection_id, envelope.batch_id)
        parts = self._batches.setdefault(key, {})
        parts[envelope.chunk_index] = envelope
        whole, reason = _assemble(parts)
        if whole is not None:
            del self._batches[key]
        while len(self._batches) > _BATCHES_HELD:
            del self._batches[next(iter(self._batches))]
        return whole, reason


__all__ = [
    "EnvelopeAssembler",
    "FoldedPublication",
    "fold_publications",
    "max_record_bytes",
    "split_envelope",
]
