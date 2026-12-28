# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the ready limit: read, decide per repository, then move the changes (OMN-27100).

The settings record, the PR watcher's state, the ledger's holds and the tickets' parents are read first. One that fails
ends the pass with nothing changed and the failure named. Writes are made only when the settings store's own record says
``act``: a request that carries settings, or asks for a shadow pass, decides and reports.

A draft is made label first. A draft of ours without the label waits too when the newest Lab line of its body passes at
the present head (the rule of ``ModelLabLineRule``). It stays a draft, with the reason said, when a sentence of the body
says it is not ready, it conflicts with its base, or the hosted evidence check did not pass at the head. That check passes
only on a verified verdict, which a binding nobody else accepted cannot get. A fact not read leaves the draft too.
A qualifying one is decided as a labelled draft and gets the label first, so a return that stops part way is retried. A
change comes back base first, while it is still a draft, so its full run starts once, at the head that has the base in it.
"""

from __future__ import annotations

import re

from omnibase_core.container import ModelONEXContainer

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.models.model_lab_line_rule import load_lab_line_rule
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.decide_ready_limit import (
    class_index,
    decide_ready_limit,
    ticket_of,
)
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.ticket_parents import (
    read_ticket_parents,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelReadyLimitRequest,
    ModelReadyLimitResult,
    ModelReadyPlan,
    ModelReadyRow,
    ModelReadyWrite,
    ModelTicketParents,
    ReadyMove,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    READY_LIMIT_PORTS,
    ProtocolReadyLimitPorts,
    ProtocolReadyWriter,
    ReadyLimitReadError,
    ReadyLimitWriteError,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts import (
    holds_in_force,
)

#: The hosted check that passes only when every binding of the change was accepted and verified.
_EVIDENCE_CHECK = "repo-evidence / dod-verify"
_LAB_LINE = re.compile(r"^\s*Lab:")
_NOT_READY = re.compile(
    r"(?i)\b(?:(?:does|will) not close|not (?:yet )?proven|stacked|do not merge|not ready)\b"
)


def _proven_at_head(change: ModelReadyChange) -> bool:
    """The newest Lab line of the body names this head and records a pass."""
    rule = load_lab_line_rule()
    lines = change.body.splitlines()
    for at in range(len(lines) - 1, -1, -1):
        if _LAB_LINE.match(lines[at]):
            named = re.search(rf"\bhead={change.head_sha}\b", lines[at])
            return bool(named) and rule.passes(rule.records(lines, at))
    return False


def _unready(change: ModelReadyChange) -> str:
    """Why a proven draft without the label stays a draft, or ''. Holds, queue and ticket are the decision's."""
    if said := _NOT_READY.search(change.body):
        return f"its body says it is not ready: {said.group(0).lower()!r}"
    if not change.conflicted and change.merge_state in (None, "", "UNKNOWN"):
        return "conflict with its base not read"
    runs = [run for run in change.check_runs if run[0] == _EVIDENCE_CHECK]
    if not change.checks_read or not runs:
        return f"{_EVIDENCE_CHECK} not read"
    if any(run[2] == "failure" for run in runs):
        return f"{_EVIDENCE_CHECK} failed: a new binding may be unaccepted"
    if any((run[1], run[2]) != ("completed", "success") for run in runs):
        return f"{_EVIDENCE_CHECK} not read"
    return ""


def _decide(
    repository: str,
    changes: list[ModelReadyChange],
    tickets: ModelTicketParents,
    settings: ModelLandingPriority,
) -> ModelReadyPlan:
    """The decision, with a qualifying draft that has no label standing as a labelled one."""
    unlabelled = [c for c in changes if c.draft and settings.label not in c.labels]
    kept = {c.number: why for c in unlabelled if (why := _unready(c))}
    proven = {c.number for c in unlabelled} - kept.keys()
    plan = decide_ready_limit(
        repository,
        [
            c.model_copy(update={"labels": (*c.labels, settings.label)})
            if c.number in proven
            else c
            for c in changes
            if c.number not in kept
        ],
        tickets,
        settings,
    )
    rows = [
        row.model_copy(update={"labelled": False}) if row.number in proven else row
        for row in plan.rows
    ]
    for change in unlabelled:
        if change.number in kept:
            index = class_index(ticket_of(change), tickets, settings)
            rows.append(
                ModelReadyRow(
                    number=change.number,
                    head_sha=change.head_sha,
                    priority_class=None
                    if index is None
                    else settings.classes[index].name,
                    move="leave",
                    why=kept[change.number],
                    labelled=False,
                )
            )
    return plan.model_copy(update={"rows": tuple(rows)})


class HandlerLandingReadyLimit:
    """Keeps the declared number of our changes ready in each repository, highest class first."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._ports: ProtocolReadyLimitPorts = container.get_service(READY_LIMIT_PORTS)

    def handle(self, request: ModelReadyLimitRequest) -> ModelReadyLimitResult:
        try:
            settings = request.settings or self._ports.settings()
            plans = (
                self._named_plans(settings, request.label_drafts)
                if request.label_drafts
                else self._plans(settings)
            )
        except ReadyLimitReadError as exc:
            return ModelReadyLimitResult(
                correlation_id=request.correlation_id, unread=str(exc)
            )
        if not settings.act or request.shadow or request.settings is not None:
            return ModelReadyLimitResult(
                correlation_id=request.correlation_id, plans=plans
            )
        writer = self._ports.writer(settings)
        return ModelReadyLimitResult(
            correlation_id=request.correlation_id,
            acted=True,
            plans=plans,
            writes=tuple(
                write
                for plan in plans
                for write in self._writes(writer, settings.label, plan)
            ),
        )

    def _writes(
        self, writer: ProtocolReadyWriter, label: str, plan: ModelReadyPlan
    ) -> list[ModelReadyWrite]:
        """The plan's writes; nothing comes back after a draft that failed, so the limit is never passed."""
        rows = (*plan.moved("label"), *plan.moved("unlabel"), *plan.moved("draft"))
        writes = [self._write(writer, label, plan.repository, row) for row in rows]
        if all(write.done for write in writes if write.move == "draft"):
            writes += [
                self._write(writer, label, plan.repository, row)
                for row in plan.moved("return")
            ]
        return writes

    def _plans(self, settings: ModelLandingPriority) -> tuple[ModelReadyPlan, ...]:
        now = self._ports.now()
        read = self._ports.changes(
            settings.repositories,
            now=now,
            max_age_seconds=settings.state_max_age_seconds,
        )
        holds = self._ports.holds(window_hours=settings.hold_window_hours)
        ours: dict[str, list[ModelReadyChange]] = {
            repository: [
                change.model_copy(
                    update={
                        "holds": holds_in_force(
                            holds,
                            repository=repository,
                            pr_number=change.number,
                            now=now,
                        ),
                        "conflicted": change.conflicted
                        or change.merge_state == "DIRTY",
                    }
                )
                for change in read[repository]
                if change.author in settings.authors
                and (
                    not change.draft
                    or settings.label in change.labels
                    or _proven_at_head(change)
                )
            ]
            for repository in settings.repositories
        }
        tickets = read_ticket_parents(
            {ticket_of(c) for changes in ours.values() for c in changes},
            settings,
            self._ports.tickets(settings),
        )
        return tuple(
            _decide(repository, changes, tickets, settings)
            for repository, changes in ours.items()
        )

    def _named_plans(
        self, settings: ModelLandingPriority, named: tuple[str, ...]
    ) -> tuple[ModelReadyPlan, ...]:
        """One plan per repository for the named changes: a draft of ours with no hold gets the label.

        A draft made by hand carries no label, so the pass would never bring it back. Once labelled it is an ordinary
        waiting draft, and the store keeps no list that would bring back a change someone drafts again later.
        """
        wanted: dict[str, set[int]] = {}
        for name in named:
            repository, _, text = name.partition("#")
            wanted.setdefault(repository, set()).add(int(text))
        if unknown := sorted(set(wanted) - set(settings.repositories)):
            raise ReadyLimitReadError(
                f"named drafts: the settings record declares no repository {', '.join(unknown)}"
            )
        now = self._ports.now()
        read = self._ports.changes(
            settings.repositories,
            now=now,
            max_age_seconds=settings.state_max_age_seconds,
        )
        holds = self._ports.holds(window_hours=settings.hold_window_hours)
        plans: list[ModelReadyPlan] = []
        for repository, numbers in wanted.items():
            found = {c.number: c for c in read[repository]}
            rows: list[ModelReadyRow] = []
            for number in sorted(numbers):
                change = found.get(number)
                held = holds_in_force(
                    holds, repository=repository, pr_number=number, now=now
                )
                move: ReadyMove = "leave"
                if change is None:
                    why = "not an open change the watcher read"
                elif change.author not in settings.authors:
                    why = "another author's change"
                elif not change.draft:
                    why = "not a draft"
                elif settings.label in change.labels:
                    move, why = "keep", "already carries the label"
                elif held:
                    why = f"held by {', '.join(held)}"
                else:
                    move, why = "label", "named by the install step"
                rows.append(
                    ModelReadyRow(
                        number=number,
                        head_sha=change.head_sha if change else "",
                        priority_class=None,
                        move=move,
                        why=why,
                    )
                )
            ready = sum(
                1
                for c in found.values()
                if c.author in settings.authors and not c.draft
            )
            plans.append(
                ModelReadyPlan(
                    repository=repository,
                    limit=settings.repositories[repository].ready,
                    ready_before=ready,
                    ready_after=ready,
                    rows=tuple(rows),
                )
            )
        return tuple(plans)

    @staticmethod
    def _write(
        writer: ProtocolReadyWriter, label: str, repository: str, row: ModelReadyRow
    ) -> ModelReadyWrite:
        head = row.head_sha
        try:
            if row.move == "label":
                writer.label(repository, row.number, head, add=label)
            elif row.move == "draft":
                writer.label(repository, row.number, head, add=label)
                writer.draft(repository, row.number, head)
            else:
                if row.move == "return":
                    # A draft that had no label gets it first: a return that stops here is retried.
                    if not row.labelled:
                        writer.label(repository, row.number, head, add=label)
                    head = writer.update_base(repository, row.number, head)
                    writer.ready(repository, row.number, head)
                writer.label(repository, row.number, head, remove=label)
        except ReadyLimitWriteError as exc:
            return ModelReadyWrite(
                repository=repository,
                number=row.number,
                move=row.move,
                done=False,
                detail=str(exc),
            )
        return ModelReadyWrite(
            repository=repository, number=row.number, move=row.move, done=True
        )


__all__ = ["HandlerLandingReadyLimit"]
