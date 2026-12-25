# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two fact producers of the RSD arm comparison (OMN-28005, the plan's T3 and T4).

T4, the merge fact, is read by the plan's operational definition: "required checks green at merge" is "merged through the protected path
with no bypass". For each merged pull request, in this order:

1. ``red``: the watcher read the head's checks at or after the merge and a required context's latest run on that head had failed
   (``failure``, ``timed_out``, ``startup_failure``, ``action_required``) before the merge. A merge over a red required check is a bypass.
2. ``green`` by the runs: every required context has a completed green run on that head, finished before the merge.
3. ``green`` by the protected path: the base branch's protection, as the watcher last read it, is on, applies to administrators and names
   required contexts, so a merge could not pass a red one. The read is current protection, not its history: the evidence line prints its read
   time, and a branch whose protection cannot be read, is off, or lets an administrator bypass (or is guarded by rulesets whose bypass list
   the watcher does not read) is not green by this rule.
4. ``unknown`` otherwise, with the reason. An unknown fact stays unknown: the outcomes node removes the ticket from the cohort with its hours
   and counts it, and no verdict is stated while too many are.

Reds after hand-off count the required-or-not contexts whose latest run on the merged head failed at or after the first hand-off row
(``MSG`` to ``landing-controller`` with ``needs=land``) of that pull request. The watcher keeps the latest run per context, so a red cleared by
a rerun is not seen: the figure is a lower bound, printed as such. A pull request with no hand-off row has no reds after one (0) when the rows
cover its merge, and ``None`` (unread) when they do not or when the head's checks were not read.

T3, the reopen fact: a ticket whose recorded state changes show a move out of ``completed`` into a state that is neither ``completed`` nor
``canceled`` after its first merge is reopened at the first such change; a ticket whose history was read with no such change is listed with
``reopened_at`` None; a ticket not read is not listed, which the outcomes node reads as unread.

Pure: no clock, file, network or protocol. Every window is the request's.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime

from omnimarket.nodes.node_rsd_arm_facts_compute.models.model_rsd_arm_facts import (
    EnumMergeClass,
    EnumMergeMechanism,
    ModelBaseProtection,
    ModelCheckRun,
    ModelHeadChecks,
    ModelMergeClassification,
    ModelMergedPr,
    ModelPrFactOut,
    ModelReopenFactOut,
    ModelRsdArmFactsRequest,
    ModelRsdArmFactsResult,
    ModelSourcePrs,
    ModelSourceReopens,
)

_TICKET_RE = re.compile(r"OMN-[0-9]+")
_ROW_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| ([A-Z][A-Z-]*) \| (.*)$"
)
_CELL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)=(.*)$", re.DOTALL)
_PR_REF_RE = re.compile(r"(?:[\w.-]+/)?([\w.-]+)#([0-9]+)")
_RED = frozenset({"failure", "timed_out", "startup_failure", "action_required"})
_GREEN = frozenset({"success", "neutral", "skipped"})
_OPEN_TYPES_EXCLUDED = frozenset({"completed", "canceled"})
_HANDOFF_RECIPIENT = "landing-controller"
LOWER_BOUND_NOTE = "reds after hand-off are a lower bound: the watcher keeps each context's latest run, so a red cleared by a rerun is not seen"


def _stamp(at: datetime | None) -> str:
    return "unread" if at is None else at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _key(repository: str, number: int) -> tuple[str, int]:
    return (repository.replace("-", "_").lower(), number)


def _tickets(title: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_TICKET_RE.findall(title)))


def _refs(cell: str) -> list[tuple[str, int]]:
    return [_key(m.group(1), int(m.group(2))) for m in _PR_REF_RE.finditer(cell)]


def parse_ledger_facts(
    rows: tuple[str, ...],
) -> tuple[dict[tuple[str, int], datetime], set[tuple[str, int]]]:
    """The first hand-off time of each pull request and the pull requests a hand-merge STATUS row names.

    A hand-off is a ``MSG`` to ``landing-controller`` with ``needs=land``; a hand-merge is a ``STATUS`` row with a ``pr=`` and a ``merged=`` cell."""
    handoffs: dict[tuple[str, int], datetime] = {}
    hand_merged: set[tuple[str, int]] = set()
    for line in rows:
        match = _ROW_RE.match(line.strip())
        if not match:
            continue
        kind = match.group(2)
        if kind not in {"MSG", "STATUS"}:
            continue
        cells: dict[str, str] = {}
        for cell in (c.strip() for c in match.group(3).split(" | ")):
            named = _CELL_RE.match(cell)
            if named:
                cells.setdefault(named.group(1), named.group(2).strip())
        if "pr" not in cells:
            continue
        at = datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if kind == "MSG":
            if cells.get("to") != _HANDOFF_RECIPIENT or cells.get("needs") != "land":
                continue
            for ref in _refs(cells["pr"]):
                if ref not in handoffs or at < handoffs[ref]:
                    handoffs[ref] = at
        elif "merged" in cells:
            hand_merged.update(_refs(cells["pr"]))
    return handoffs, hand_merged


def _protection(
    request: ModelRsdArmFactsRequest, pr: ModelMergedPr
) -> ModelBaseProtection | None:
    wanted = (pr.repository.replace("-", "_").lower(), pr.base)
    for item in request.protections:
        if (item.repository.replace("-", "_").lower(), item.branch) == wanted:
            return item
    return None


def _finished_by(run: ModelCheckRun, merged_at: datetime) -> bool:
    """A run with no recorded time is not held against the merge; a run that finished after it says nothing of it."""
    return run.at is None or run.at <= merged_at


def _classify(
    pr: ModelMergedPr,
    protection: ModelBaseProtection | None,
    checks: ModelHeadChecks | None,
) -> tuple[EnumMergeClass, str]:
    """The class of one merge and the evidence beside it, by the rules in the module docstring."""
    required = (
        sorted(set(protection.contexts) | set(protection.rule_contexts))
        if protection is not None and protection.readable
        else []
    )
    head = checks if checks is not None and checks.sha == pr.head_sha else None
    runs = {run.name: run for run in head.runs} if head is not None else {}
    seen = (
        f"head checks read {_stamp(head.read_at)}, {len(runs)} runs"
        if head is not None
        else "head checks not read"
    )
    if head is not None and head.read_at >= pr.merged_at:
        reds = sorted(
            name
            for name in required
            if name in runs
            and runs[name].conclusion in _RED
            and _finished_by(runs[name], pr.merged_at)
        )
        if reds:
            return (
                EnumMergeClass.RED,
                f"required context red at merge: {', '.join(reds)}; {seen}",
            )
    if (
        required
        and head is not None
        and all(
            name in runs
            and runs[name].status == "completed"
            and runs[name].conclusion in _GREEN
            and _finished_by(runs[name], pr.merged_at)
            for name in required
        )
    ):
        return (
            EnumMergeClass.GREEN,
            f"every one of {len(required)} required contexts green on the head before the merge; {seen}",
        )
    if protection is None or not protection.readable:
        return (
            EnumMergeClass.UNKNOWN,
            f"base branch {pr.base} protection not read; {seen}",
        )
    if not protection.protected and not protection.rule_contexts:
        return EnumMergeClass.UNKNOWN, f"base branch {pr.base} unprotected; {seen}"
    if not required:
        return (
            EnumMergeClass.UNKNOWN,
            f"base branch {pr.base} names no required context; {seen}",
        )
    if not protection.enforce_admins:
        return (
            EnumMergeClass.UNKNOWN,
            f"base branch {pr.base} lets an administrator bypass its {len(required)} required contexts (bypass list unread); {seen}",
        )
    return (
        EnumMergeClass.GREEN,
        f"protected path: {pr.base} enforces {len(required)} required contexts on administrators, read {_stamp(protection.read_at)}; {seen}",
    )


def _reds_after(
    handoff_at: datetime | None,
    covered: bool,
    pr: ModelMergedPr,
    checks: ModelHeadChecks | None,
) -> int | None:
    if handoff_at is None:
        return 0 if covered else None
    if checks is None or checks.sha != pr.head_sha:
        return None
    return sum(
        1
        for run in checks.runs
        if run.conclusion in _RED and run.at is not None and run.at >= handoff_at
    )


class HandlerRsdArmFacts:
    """``handle(ModelRsdArmFactsRequest) -> ModelRsdArmFactsResult``."""

    def handle(self, request: ModelRsdArmFactsRequest) -> ModelRsdArmFactsResult:
        handoffs, hand_merged = parse_ledger_facts(request.rows)
        checks_by_pr = {_key(c.repository, c.number): c for c in request.checks}
        covered_from = request.rows_covers_from
        facts: list[ModelPrFactOut] = []
        rows: list[ModelMergeClassification] = []
        unnamed = 0
        for pr in sorted(
            request.merged, key=lambda p: (p.merged_at, p.repository, p.number)
        ):
            key = _key(pr.repository, pr.number)
            tickets = _tickets(pr.title)
            if not tickets:
                unnamed += 1
                continue
            protection = _protection(request, pr)
            checks = checks_by_pr.get(key)
            merge_class, evidence = _classify(pr, protection, checks)
            handoff_at = handoffs.get(key)
            covered = covered_from is not None and covered_from <= pr.merged_at
            reds = _reds_after(handoff_at, covered, pr, checks)
            mechanism = (
                EnumMergeMechanism.HAND_MERGE
                if key in hand_merged
                else EnumMergeMechanism.PROTECTED_PATH
                if protection is not None
                and protection.readable
                and protection.protected
                else EnumMergeMechanism.UNPROTECTED
            )
            facts.append(
                ModelPrFactOut(
                    repository=pr.repository,
                    number=pr.number,
                    tickets=tickets,
                    merged_at=pr.merged_at,
                    required_green_at_merge=None
                    if merge_class is EnumMergeClass.UNKNOWN
                    else merge_class is EnumMergeClass.GREEN,
                    reds_after_handoff=reds,
                )
            )
            rows.append(
                ModelMergeClassification(
                    repository=pr.repository,
                    number=pr.number,
                    tickets=tickets,
                    merged_at=pr.merged_at,
                    merge_class=merge_class,
                    mechanism=mechanism,
                    evidence=evidence,
                    reds_after_handoff=reds,
                    handed_off_at=handoff_at,
                )
            )
        for open_pr in request.open_prs:
            tickets = _tickets(open_pr.title)
            if tickets:
                facts.append(
                    ModelPrFactOut(
                        repository=open_pr.repository,
                        number=open_pr.number,
                        tickets=tickets,
                    )
                )
        merges = [p.merged_at for p in request.merged]
        source = ModelSourcePrs(
            read_at=request.watcher_read_at,
            basis=f"{request.watcher_basis}; merge facts by the protected-path rule of node_rsd_arm_facts_compute; {LOWER_BOUND_NOTE}",
            covers_from=min(merges) if merges else None,
            pull_requests=tuple(facts),
        )
        counts = {c: sum(1 for r in rows if r.merge_class is c) for c in EnumMergeClass}
        share = (
            (counts[EnumMergeClass.GREEN] + counts[EnumMergeClass.RED]) / len(rows)
            if rows
            else None
        )
        reopens = self._reopens(request) if request.history is not None else None
        lines = self._lines(request, rows, counts, share, unnamed, reopens)
        return ModelRsdArmFactsResult(
            pull_requests=source,
            reopens=reopens,
            classifications=tuple(rows),
            named_merged=len(rows),
            unnamed_merged=unnamed,
            green=counts[EnumMergeClass.GREEN],
            red=counts[EnumMergeClass.RED],
            unknown=counts[EnumMergeClass.UNKNOWN],
            classified_share=share,
            lines=lines,
        )

    @staticmethod
    def _reopens(request: ModelRsdArmFactsRequest) -> ModelSourceReopens:
        history = request.history
        assert history is not None
        first_merge: dict[str, datetime] = {}
        for pr in request.merged:
            for ticket in _tickets(pr.title):
                if ticket not in first_merge or pr.merged_at < first_merge[ticket]:
                    first_merge[ticket] = pr.merged_at
        changes: dict[str, list[datetime]] = defaultdict(list)
        for change in history.changes:
            merged_at = first_merge.get(change.ticket)
            if (
                merged_at is not None
                and change.from_type == "completed"
                and change.to_type not in _OPEN_TYPES_EXCLUDED
                and change.at > merged_at
            ):
                changes[change.ticket].append(change.at)
        return ModelSourceReopens(
            read_at=history.read_at,
            basis=history.basis,
            tickets=tuple(
                ModelReopenFactOut(
                    ticket=ticket,
                    reopened_at=min(changes[ticket]) if changes.get(ticket) else None,
                )
                for ticket in dict.fromkeys(history.tickets_read)
            ),
        )

    @staticmethod
    def _lines(
        request: ModelRsdArmFactsRequest,
        rows: list[ModelMergeClassification],
        counts: dict[EnumMergeClass, int],
        share: float | None,
        unnamed: int,
        reopens: ModelSourceReopens | None,
    ) -> tuple[str, ...]:
        shown = "n/a" if share is None else f"{share:.0%}"
        out = [
            f"merge facts: {len(rows)} merged pull requests name a ticket (green {counts[EnumMergeClass.GREEN]}, red {counts[EnumMergeClass.RED]}, "
            f"unknown {counts[EnumMergeClass.UNKNOWN]}; classified {shown}); {unnamed} merged name none and are left out; "
            f"watcher read {_stamp(request.watcher_read_at)}; {LOWER_BOUND_NOTE}",
        ]
        if reopens is None:
            out.append("reopen facts: unread (no ticket history was given)")
        else:
            reopened = sum(1 for t in reopens.tickets if t.reopened_at is not None)
            out.append(
                f"reopen facts: {len(reopens.tickets)} tickets read, {reopened} reopened; {reopens.basis}, read {_stamp(reopens.read_at)}"
            )
        for row in sorted(rows, key=lambda r: r.merged_at, reverse=True)[
            : request.sample_size
        ]:
            reds = (
                "unread"
                if row.reds_after_handoff is None
                else str(row.reds_after_handoff)
            )
            out.append(
                f"{row.repository}#{row.number} {','.join(row.tickets)} merged {_stamp(row.merged_at)} {row.merge_class.value} "
                f"({row.mechanism.value}) reds_after_handoff={reds} handoff={'none' if row.handed_off_at is None else _stamp(row.handed_off_at)}: {row.evidence}"
            )
        return tuple(out)
