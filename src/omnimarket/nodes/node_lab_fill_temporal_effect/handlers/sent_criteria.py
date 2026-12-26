# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which quoted criterion block a lane name was sent with, noted in the queue's documents (OMN-28209).

The queue keeps one brief a name, the last one written, so a name used again for each send of a ticket says nothing
about what an earlier job of it ran with. The step that holds a line's lease notes the block of each line it is about to
judge; that step is the one writer of these documents.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol

from pydantic import AwareDatetime, TypeAdapter

#: Key prefix of a lane name's notes, oldest first: a JSON list of time and block. No lane name starts with ``@``.
SENT_PREFIX = "@sent-criteria/"

_NOTES: TypeAdapter[list[tuple[AwareDatetime, str]]] = TypeAdapter(
    list[tuple[AwareDatetime, str]]
)


class ProtocolQueueDocuments(Protocol):
    """The part of the work queue the notes are kept in."""

    def document(self, item: str) -> str | None: ...
    def put_document(self, item: str, text: str) -> None: ...


def _notes(
    queue: ProtocolQueueDocuments, lane: str, prefix: str = SENT_PREFIX
) -> list[tuple[datetime, str]] | None:
    """The stored notes, empty when there are none; None when they cannot be read."""
    if (stored := queue.document(prefix + lane)) is None:
        return []
    try:
        return _NOTES.validate_json(stored)
    except ValueError:
        return None


def note_sent(
    queue: ProtocolQueueDocuments,
    lane: str,
    block: str,
    at: datetime,
    keep: timedelta,
    prefix: str = SENT_PREFIX,
) -> None:
    """Note that ``lane`` is sent with ``block`` at ``at``.

    A block equal to the last note's adds nothing: the earlier time already answers for it. Notes older than ``keep``
    are dropped except the newest of them, which is what the name ran with when that time began. Unreadable notes are
    started again, so a claim before now stays unanswered.
    """
    held = _notes(queue, lane, prefix) or []
    if held and held[-1][1] == block:
        return
    old = [note for note in held if note[0] < at - keep]
    held = [*old[-1:], *held[len(old) :], (at, block)]
    queue.put_document(prefix + lane, _NOTES.dump_json(held).decode())


def sent_block(
    queue: ProtocolQueueDocuments, lane: str, claimed_at: datetime
) -> str | None:
    """The block ``lane`` ran with when it claimed at ``claimed_at``.

    Only when a note from before the claim exists and every note from that one until now is equal; else None.
    """
    held = _notes(queue, lane) or []
    before = sum(at <= claimed_at for at, _ in held)
    if not before:
        return None
    blocks = {block for _, block in held[before - 1 :]}
    return blocks.pop() if len(blocks) == 1 else None


def noted_at(
    queue: ProtocolQueueDocuments, lane: str, at: datetime, prefix: str
) -> str | None:
    """The last note under ``prefix`` from before ``at``: what ``lane`` ran with when it ended then."""
    before = [
        block for noted, block in _notes(queue, lane, prefix) or [] if noted <= at
    ]
    return before[-1] if before else None


__all__ = ["SENT_PREFIX", "note_sent", "noted_at", "sent_block"]
