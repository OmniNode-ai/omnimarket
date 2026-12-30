# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One read-only queue line for each requirement the newest closer run is missing a lab reading of (OMN-28330).

The sprint closer puts its list on the bus after each run. This read takes the newest list and answers the lines to
load; the caller loads them through ``queue-load``'s own load and records each as settled, so the same requirement text
with the same merged changes is queued once. A list that is absent, unreadable or too old answers no line and says so.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC

from pydantic import ValidationError

from omnimarket.models.readings_owed import ModelReadingOwed, ModelReadingsOwedList
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    DEFAULT_MODEL,
    NO_PR,
    ModelLaneQueueLine,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_owed_readings import (
    ModelOwedReadingLine,
    ModelOwedReadingsRequest,
    ModelOwedReadingsResult,
)


def reading_key(owed: ModelReadingOwed) -> str:
    """The ticket, the requirement's text hash and the merged changes: a new text or a new merge is a new reading."""
    facts = "|".join(
        (owed.ticket_id, owed.criterion_hash, *sorted(owed.merged_changes))
    )
    return hashlib.sha256(facts.encode("utf-8")).hexdigest()


def reading_line(
    owed: ModelReadingOwed, key: str, read_at: str, host: str, record_command: str
) -> ModelOwedReadingLine:
    """The queue line of one missing reading: the requirement's own words and the recording command."""
    lane = f"reading-{owed.ticket_id.lower()}-{owed.label.lower()}-{key[:8]}"
    words = owed.criterion_text.replace("\t", " ").splitlines()
    brief = "\n".join(
        (
            f"# Brief: {lane} ({owed.ticket_id})",
            f"Read at: {read_at}",
            "kind: analysis",
            f"Context: the sprint closer is missing a lab reading of {owed.label} of {owed.ticket_id}. Its merged "
            f"changes are {', '.join(owed.merged_changes)}. Read on a lab host whether the requirement below is met "
            "where those changes run. Change no code.",
            f"Record the reading with `{record_command}`: ticket {owed.ticket_id}, label {owed.label}, requirement "
            f"text hash {owed.criterion_hash}. Record it whether the requirement is met or not.",
            f"ticket-criteria: {owed.ticket_id}",
            *(f"> {word}" for word in words),
        )
    )
    line = ModelLaneQueueLine(
        lane=lane,
        ticket=owed.ticket_id,
        repo=owed.repositories[0],
        host=host,
        pr=NO_PR,
        brief=brief,
        model=DEFAULT_MODEL,
    )
    return ModelOwedReadingLine(
        key=key, ticket=owed.ticket_id, label=owed.label, lane=lane, raw=line.raw
    )


def owed_reading_lines(
    request: ModelOwedReadingsRequest,
    *,
    settled: Callable[[str], bool] = lambda _key: False,
) -> ModelOwedReadingsResult:
    """The lines of the newest list's unsettled requirements, never more than the request's limit."""
    if not request.publications:
        return ModelOwedReadingsResult(unread=("list absent: the topic holds none",))
    try:
        newest = max(
            (
                ModelReadingsOwedList.model_validate_json(raw)
                for raw in request.publications
            ),
            key=lambda each: each.finished_at,
        )
    except ValidationError as exc:
        return ModelOwedReadingsResult(
            unread=(f"list unreadable: {exc.error_count()} invalid fields",)
        )
    age = int((request.read_at - newest.finished_at).total_seconds())
    if age > request.max_list_age_seconds:
        return ModelOwedReadingsResult(
            unread=(
                f"list too old: run {newest.run_id} finished {age} s ago, over the stored "
                f"{request.max_list_age_seconds} s",
            )
        )
    read_at = request.read_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines: dict[str, ModelOwedReadingLine] = {}
    unread: list[str] = []
    for owed in newest.readings_owed:
        if len(lines) >= request.max_lines:
            break
        if not (owed.criterion_text and owed.merged_changes and owed.repositories):
            unread.append(
                f"entry unreadable: {owed.ticket_id} {owed.label} names no words or no merged change"
            )
            continue
        key = reading_key(owed)
        if key in lines or settled(key):
            continue
        lines[key] = reading_line(
            owed, key, read_at, request.line_host, request.record_command
        )
    return ModelOwedReadingsResult(lines=tuple(lines.values()), unread=tuple(unread))


__all__ = ["owed_reading_lines", "reading_key", "reading_line"]
