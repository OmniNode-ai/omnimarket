# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One follow-up queue line for each merged change that left a criterion of its ticket out (OMN-26961).

A contract's ``delivers`` list lets a change carry part of a ticket. The rest then has no queued owner unless something
reads the merge. This read takes the merged changes from the clones' base branches, the ticket from the ticket read
command, and answers the lines to load; the caller loads them through ``queue-load``'s own load and records each change
as settled, so a merge is answered once.

A code line proves only the owed labels one lane can show; the others are named for the reader. When a lane can show
none of them the line is a read-only ``kind: analysis`` one, so the queue's load never refuses the follow-up for its
criteria. A change whose ticket still has an open change in the same repository is left for a later read: that change may
carry the rest.

A label is owed when the ticket lists it unticked, and neither this change nor another merged change of the ticket
delivers it, no ``delivered_by`` entry claims it, and no queue line that is still open holds it. A ticket that is closed
owes nothing. A contract with no ``delivers`` list delivers every criterion, so it owes nothing.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC
from pathlib import Path
from typing import NamedTuple

import yaml

from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    contract_delivers,
    delivered_by_entries,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    DEFAULT_MODEL,
    NO_PR,
    ModelLaneQueueLine,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    OpenChanges,
    labels_one_lane_cannot_show,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_owed_criteria import (
    ModelMergedDelivery,
    ModelOwedCriteriaRequest,
    ModelOwedCriteriaResult,
    ModelOwedLine,
)

_SUBJECT = re.compile(r"\(#(\d+)\)\s*$")
_TICKET = re.compile(r"\bOMN-\d+\b")
_CRITERION = re.compile(
    r"^[ \t]*(?:[-*][ \t]*)?(?:\[([ xX])\][ \t]*)?(?:\*\*)?(AC\d+)(?:\*\*)?[ \t]*:.*$",
    re.MULTILINE,
)
_CLOSED_STATES = frozenset({"done", "canceled", "cancelled", "duplicate"})


class TicketFacts(NamedTuple):
    state: str
    description: str


#: The ticket's state and description; None when it could not be read.
TicketReader = Callable[[str], TicketFacts | None]
#: The labels of a ticket that an open queue line already holds.
HeldLabels = Callable[[str], frozenset[str]]


def _git(clone: Path, timeout_seconds: int, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(clone), *args],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _delivery(
    repo: str, number: int, base: str, ticket: str, text: str
) -> ModelMergedDelivery | None:
    """The change's delivery, or None when its contract narrows nothing."""
    try:
        contract = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(contract, Mapping):
        return None
    delivers = contract_delivers(contract)
    if not delivers:
        return None
    items = contract.get("dod_evidence")
    return ModelMergedDelivery(
        repo=repo,
        number=number,
        base=base,
        ticket=ticket,
        delivers=tuple(label.upper() for label in delivers),
        delivered_elsewhere=tuple(
            entry.label.upper()
            for entry in delivered_by_entries(items if isinstance(items, list) else ())
        ),
    )


def contract_clones(clone_root: Path, skip_repos: Collection[str]) -> tuple[str, ...]:
    """The clones under ``clone_root`` that hold ticket contracts, by name."""
    if not clone_root.is_dir():
        return ()
    return tuple(
        sorted(
            child.name
            for child in clone_root.iterdir()
            if child.name not in skip_repos
            and (child / ".git").exists()
            and (child / "contracts").is_dir()
        )
    )


def merged_deliveries(
    clone_root: Path,
    repos: Sequence[str],
    refs: Sequence[str],
    *,
    lookback_seconds: int,
    timeout_seconds: int,
) -> tuple[ModelMergedDelivery, ...]:
    """The squash merges of the window on each clone's base branches whose contract has a ``delivers`` list, oldest
    first within a repository. A repository with no clone, or a ref the clone lacks, contributes nothing."""
    found: dict[str, ModelMergedDelivery] = {}
    for repo in repos:
        clone = clone_root / repo
        for ref in refs if clone.is_dir() else ():
            log = _git(
                clone,
                timeout_seconds,
                "log",
                "--reverse",
                f"--since={lookback_seconds} seconds ago",
                "--format=%H%x09%s",
                ref,
            )
            for row in (log or "").splitlines():
                sha, _, subject = row.partition("\t")
                number = _SUBJECT.search(subject)
                ticket = _TICKET.search(subject)
                if number is None or ticket is None:
                    continue
                text = _git(
                    clone, timeout_seconds, "show", f"{sha}:contracts/{ticket[0]}.yaml"
                )
                if text is None:
                    continue
                base = ref.rpartition("/")[2]
                change = _delivery(repo, int(number[1]), base, ticket[0], text)
                if change is not None:
                    found[change.key] = change
    return tuple(found.values())


def command_ticket_reader(
    command: str, *, timeout_seconds: int, max_age_s: int = 0
) -> TicketReader:
    """The ticket through the ticket read command (``onex ticket read``), which answers its terminal event as the last
    line of standard output. Any other answer is unread. Above zero, ``max_age_s`` lets the ticket node answer from
    its kept copy."""
    argv = shlex.split(command)
    age = ["--max-age-s", str(max_age_s)] if max_age_s > 0 else []

    def read(ticket: str) -> TicketFacts | None:
        if not argv:
            return None
        try:
            done = subprocess.run(
                [*argv, *age, ticket],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            result = json.loads(done.stdout.strip().splitlines()[-1])["payload"][
                "result"
            ]
            state = result["ticket_status"]
            description = result.get("description_body") or ""
        except (
            OSError,
            subprocess.TimeoutExpired,
            ValueError,
            LookupError,
            TypeError,
            AttributeError,
        ):
            return None
        if done.returncode != 0 or not isinstance(state, str) or not state:
            return None
        return TicketFacts(state, str(description))

    return read


def owed_labels(
    change: ModelMergedDelivery,
    facts: TicketFacts,
    delivered: frozenset[str],
) -> dict[str, str]:
    """The criteria the change leaves with no owner, by label, each as the ticket writes it."""
    if facts.state.lower() in _CLOSED_STATES:
        return {}
    covered = delivered | set(change.delivers) | set(change.delivered_elsewhere)
    return {
        found[2].upper(): found[0].strip()
        for found in _CRITERION.finditer(facts.description)
        if found[1] not in ("x", "X") and found[2].upper() not in covered
    }


def owed_line(
    change: ModelMergedDelivery, owed: Mapping[str, str], read_at: str, host: str
) -> ModelOwedLine:
    """The queue line of one change: it names the ticket and the missing labels, and quotes their criteria."""
    lane = f"owed-{change.repo.replace('_', '-')}-{change.number}"
    labels = ", ".join(owed)
    later = labels_one_lane_cannot_show(owed)
    provable = [label for label in owed if label not in later]
    context = f"Context: {change.key} merged for {change.ticket} and its contract delivers list leaves {labels} out."
    head: tuple[str, ...]
    tail: tuple[str, ...]
    if provable:
        head = (
            "kind: code",
            "own-pr=new",
            f"fix-site: {change.repo}@{change.base}:contracts/{change.ticket}.yaml",
        )
        ask = "Deliver those criteria, or show from the merged code that they are already met."
        if later:
            ask += f" {', '.join(later)} cannot be shown by one lane before its merge: report what reads it."
        tail = (f"proves: {', '.join(provable)}",)
    else:
        head = ("kind: analysis",)
        ask = "Read whether each is met where the change runs, and name who delivers each one that is not."
        tail = ()
    brief = "\n".join(
        (
            f"# Brief: {lane} ({change.ticket})",
            f"Read at: {read_at}",
            *head,
            f"cites-pr={change.key}",
            f"{context} {ask}",
            f"ticket-criteria: {change.ticket}",
            *(f"> {criterion}" for criterion in owed.values()),
            *tail,
        )
    )
    line = ModelLaneQueueLine(
        lane=lane,
        ticket=change.ticket,
        repo=change.repo,
        host=host,
        pr=NO_PR,
        brief=brief,
        model=DEFAULT_MODEL,
    )
    return ModelOwedLine(
        change=change.key,
        ticket=change.ticket,
        lane=lane,
        missing=tuple(owed),
        raw=line.raw,
    )


def owed_criteria_lines(
    request: ModelOwedCriteriaRequest,
    read_ticket: TicketReader,
    *,
    held: HeldLabels = lambda _ticket: frozenset(),
    open_changes: OpenChanges = lambda _ticket, _repo: (),
    clock: Callable[[], float] = time.monotonic,
) -> ModelOwedCriteriaResult:
    """The lines the unsettled merges owe, reading each ticket once and no more than the request allows."""
    read_at = request.read_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    deadline = clock() + request.budget_seconds
    tickets: dict[str, TicketFacts | None] = {}
    lines: list[ModelOwedLine] = []
    nothing: list[str] = []
    for change in request.merged:
        if change.key in request.settled or open_changes(change.ticket, change.repo):
            continue
        if change.ticket not in tickets:
            if len(tickets) >= request.max_ticket_reads or clock() >= deadline:
                continue
            tickets[change.ticket] = read_ticket(change.ticket)
        facts = tickets[change.ticket]
        if facts is None:
            continue
        delivered = held(change.ticket).union(
            *(
                other.delivers
                for other in request.merged
                if other.ticket == change.ticket
            ),
            *(line.missing for line in lines if line.ticket == change.ticket),
        )
        if owed := owed_labels(change, facts, delivered):
            lines.append(owed_line(change, owed, read_at, request.line_host))
        else:
            nothing.append(change.key)
    return ModelOwedCriteriaResult(
        lines=tuple(lines),
        nothing_owed=tuple(nothing),
        unread=tuple(t for t, facts in tickets.items() if facts is None),
    )
