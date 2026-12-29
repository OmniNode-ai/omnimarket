# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One queue line for each draft whose lane asked for a second reader (OMN-27838).

A lane that finishes a draft writes the request in the ledger, naming the change and its head, and nothing turned those
words into a queued line. This read takes the rows that carry them and answers the lines to load; the caller loads them
through ``queue-load``'s own load and records each head as settled. A change asks with its newest request, and only for
the head the PR watcher holds. It gets no line while a lane holds it, none when the contract at that head already carries
another lane's acceptance of every delivered label, and none when the head cannot be read, which is named.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC
from pathlib import Path

import yaml

from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    contract_delivers,
)
from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    is_accepted_binding,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    DEFAULT_MODEL,
    ModelLaneQueueLine,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    HeadDeliversReader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderDraft,
    ModelSecondReaderLine,
    ModelSecondReaderRequest,
    ModelSecondReaderResult,
    ModelSecondReaderRow,
)

_NAMED = re.compile(
    r"\b([A-Za-z][\w.-]*#\d+)\b(?:\s*\([^)]*\))?,?\s*head[= ]\s*([0-9a-f]{7,40})\b"
)
_TICKET = re.compile(r"\bOMN-\d+\b")

#: The lane that holds the change ``repo#number`` asked about by the given lane, or empty when none does.
Holder = Callable[[str, str], str]
#: Whether the contract at ``head`` of a change already carries the acceptance; None when it cannot be read.
AcceptedReader = Callable[[str, str, str], bool | None]


def _cells(raw: str) -> dict[str, str]:
    cells: dict[str, str] = {}
    for cell in raw.split(" | "):
        key, found, value = cell.strip().partition("=")
        if found and " " not in key:
            cells.setdefault(key, value)
    return cells


def asked(
    rows: Sequence[ModelSecondReaderRow], phrase: str
) -> dict[str, tuple[str, str, str]]:
    """The newest request of each change: ``repo#number`` to its head, the asking lane and the row's ticket."""
    # Words in quotes are a row talking about requests, not one asking.
    wanted = re.compile(rf"(?<![\"'`]){re.escape(phrase)}", re.IGNORECASE)
    found: dict[str, tuple[str, str, str]] = {}
    for row in sorted(rows, key=lambda each: each.raw_row.partition(" | ")[0]):
        if not wanted.search(row.raw_row):
            continue
        cells = _cells(row.raw_row)
        named = _NAMED.search(row.raw_row)
        pr, head = cells.get("pr", ""), cells.get("head", "")
        if not ("#" in pr and head):
            if named is None:
                continue
            pr, head = named[1], named[2]
        found[pr.rpartition("/")[2]] = (head, row.row_lane, cells.get("ticket", ""))
    return found


def head_accepted(clone_root: Path, timeout_seconds: int) -> AcceptedReader:
    """Read ``contracts/<ticket>.yaml`` at the head from the local clone: every delivered label accepted by a second
    lane, in an item's ``ac_bindings`` or in ``context.ac_binding_provenance``."""

    def read(pr: str, ticket: str, head: str) -> bool | None:
        try:
            done = subprocess.run(
                [
                    "git",
                    "-C",
                    str(clone_root / pr.partition("#")[0]),
                    "show",
                    f"{head}:contracts/{ticket}.yaml",
                ],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            contract = yaml.safe_load(done.stdout) if done.returncode == 0 else None
        except (OSError, subprocess.SubprocessError, yaml.YAMLError, ValueError):
            return None
        if not isinstance(contract, dict):
            return None
        records = [
            record
            for item in contract.get("dod_evidence") or ()
            if isinstance(item, dict)
            for record in item.get("ac_bindings") or ()
        ]
        context = contract.get("context")
        if isinstance(context, dict):
            provenance = context.get("ac_binding_provenance")
            if isinstance(provenance, dict):
                records += [r for each in provenance.values() for r in each or ()]
        accepted = {
            str(record.get("label", "")).upper()
            for record in records
            if isinstance(record, dict) and is_accepted_binding(record)
        }
        delivers = {label.upper() for label in contract_delivers(contract)}
        return bool(delivers) and delivers <= accepted

    return read


def _line(
    pr: str,
    head: str,
    ticket: str,
    labels: Sequence[str],
    read_at: str,
    host: str,
) -> ModelSecondReaderLine:
    repo, _, number = pr.partition("#")
    # The -v ending and the declared review lane are what the queue door reads as an acceptance line.
    lane = f"reading2-{repo.replace('_', '-')}-{number}-{head[:8]}-v"
    brief = "\n".join(
        (
            f"# Brief: {lane} ({ticket})",
            f"Read at: {read_at}",
            "Lane kind: review-readiness",
            "Exclusion: reads one draft as its second lane; marks nothing ready, arms nothing, merges nothing",
            "kind: code",
            f"continues-pr={pr}",
            f"Task: the draft {pr} at head {head} waits for a second reader from another lane. Accept each delivered "
            f"binding of contracts/{ticket}.yaml, under your own lane name and never the name in proposed_by, when its "
            "check passes at the head and fails on the merge base, and one fault for each clause of the criterion and "
            "one for each caller, planted on a line the change added or edited, turns a test red. Refuse only for a "
            "defect present at the head, or a fault that stays green on a changed line a real caller can reach, with "
            "one sentence saying what a user or a program would see. A head that has moved since is read as it is now. "
            "After the acceptance is recorded and pushed, run the lab proof at the pushed head "
            "and write its Lab line into the change text, starting `Lab: head=<full 40-character sha of the pushed head>`, "
            "with the results of tests/ci and tests/contracts among them, where the repository has those folders; "
            "a run that does not finish is written as unfinished.",
            f"proves: {', '.join(labels)}",
        )
    )
    line = ModelLaneQueueLine(
        lane=lane,
        ticket=ticket,
        repo=repo,
        host=host,
        pr=pr,
        brief=brief,
        model=DEFAULT_MODEL,
    )
    return ModelSecondReaderLine(key=f"{pr}@{head}", lane=lane, raw=line.raw)


def second_reader_lines(
    request: ModelSecondReaderRequest,
    read_delivers: HeadDeliversReader,
    accepted: AcceptedReader,
    *,
    held: Holder = lambda _pr, _lane: "",
    settled: Callable[[str], bool] = lambda _key: False,
) -> ModelSecondReaderResult:
    """The lines of the waiting drafts, never more than the request's limit."""
    read_at = request.read_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines: list[ModelSecondReaderLine] = []
    unread: list[str] = []
    for pr, (named_head, lane, row_ticket) in asked(
        request.rows, request.phrase
    ).items():
        if len(lines) >= request.max_lines:
            break
        facts = request.drafts.get(pr, ModelSecondReaderDraft())
        head = facts.head_sha
        if not (
            facts.state.upper() == "OPEN"
            and facts.draft
            and head.startswith(named_head)
            and not settled(f"{pr}@{head}")
        ):
            continue
        titled = _TICKET.search(facts.title)
        ticket = titled[0] if titled else row_ticket
        if not _TICKET.fullmatch(ticket):
            unread.append(f"{pr}: no ticket in its title or its request")
            continue
        if held(pr, lane):
            continue
        delivers = read_delivers(pr, ticket)
        if not delivers.labels:
            unread.append(f"{pr}: {delivers.unread}")
            continue
        found = accepted(pr, ticket, head)
        if found is None:
            unread.append(f"{pr}: the contract at head {head} is not readable")
        elif not found:
            lines.append(
                _line(pr, head, ticket, delivers.labels, read_at, request.line_host)
            )
    return ModelSecondReaderResult(lines=tuple(lines), unread=tuple(unread))


__all__ = ["asked", "head_accepted", "second_reader_lines"]
