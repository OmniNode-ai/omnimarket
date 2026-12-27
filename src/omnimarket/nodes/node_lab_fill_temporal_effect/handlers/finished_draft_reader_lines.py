# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One second-reader queue line for each new head a worker finished as a draft (OMN-24520).

The close-out of a worker is its TERMINAL row. A row that ends a change ready for a second reader names its pull request
and head; this read answers the line to load for it. The caller loads it through ``queue-load``'s own load and records the
change and head as settled, so one head is queued once. A change that is not an open draft answers no line and is not
settled: the watcher may not have read it yet, so a later pass asks again. A draft whose lane is itself a reader
answers no line, so a second reader's close-out queues no further reader.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    DEFAULT_MODEL,
    ModelLaneQueueLine,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_reader_lines import (
    ModelFinishedDraft,
    ModelReaderLine,
    ModelReaderLinesRequest,
    ModelReaderLinesResult,
)

#: How much of a head's commit id identifies it, so a short and a full writing of one head are one.
_HEAD_CHARS = 12

#: The order the reader line carries, in the words of the requirement.
BEFORE_ACCEPTANCE = (
    "Before an acceptance, in a clean container like the hosted one, join the branch with present dev without pushing "
    "and run every lint-group command, tests/ci and tests/contracts. Name a red that dev alone also shows without "
    "charging it, and refuse on any other red."
)


def reader_key(draft: ModelFinishedDraft) -> str:
    """The pull request and the head: a new head is a new reading."""
    facts = f"{draft.pr}|{draft.head[:_HEAD_CHARS]}"
    return hashlib.sha256(facts.encode("utf-8")).hexdigest()


def reader_line(
    draft: ModelFinishedDraft, key: str, read_at: str, host: str
) -> ModelReaderLine:
    """The queue line of one second reading of ``draft``."""
    repo, _, number = draft.pr.partition("#")
    lane = f"reader-{repo}-{number}-{draft.head[:8]}"
    brief = "\n".join(
        (
            f"# Brief: {lane} ({draft.ticket})",
            f"Read at: {read_at}",
            "kind: analysis",
            f"second-lane-pr={draft.pr}",
            f"Context: the worker {draft.lane} ended with the draft {draft.pr} at head {draft.head} ready for a second "
            "reader. You are that second reader, a different worker. Read the change at that head and accept or refuse "
            "it. Change no code. If the head of the change has moved, say so and accept nothing.",
            BEFORE_ACCEPTANCE,
        )
    )
    line = ModelLaneQueueLine(
        lane=lane,
        ticket=draft.ticket,
        repo=repo,
        host=host,
        pr=draft.pr,
        brief=brief,
        model=DEFAULT_MODEL,
    )
    return ModelReaderLine(
        key=key, ticket=draft.ticket, pr=draft.pr, lane=lane, raw=line.raw
    )


def finished_draft_reader_lines(
    request: ModelReaderLinesRequest,
    *,
    is_draft: Callable[[str], bool],
    is_reader: Callable[[str], bool] = lambda _lane: False,
    settled: Callable[[str], bool] = lambda _key: False,
) -> ModelReaderLinesResult:
    """The lines of each pull request's newest finished head that is an open draft and has no line yet."""
    newest = {
        draft.pr: draft
        for draft in sorted(
            (draft for draft in request.drafts if not is_reader(draft.lane)),
            key=lambda each: each.ended_at,
        )
    }
    read_at = request.read_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines: list[ModelReaderLine] = []
    for draft in newest.values():
        key = reader_key(draft)
        if settled(key) or not is_draft(draft.pr):
            continue
        lines.append(reader_line(draft, key, read_at, request.line_host))
    return ModelReaderLinesResult(lines=tuple(lines))


__all__ = [
    "finished_draft_reader_lines",
    "reader_key",
    "reader_line",
]
