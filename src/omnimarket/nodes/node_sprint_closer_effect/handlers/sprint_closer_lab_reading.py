# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a second worker's lab reading answers an "integrated:" requirement (OMN-28327).

The judging half is pure and reads only the ticket's evidence. The collecting half reads the publications the sources
hand it, the ticket's merged changes and what each read revision contains, and reports what it could not read as
unread, never as absent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from temporalio import workflow

from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.criterion_reading import (
    EnumReadingVerdict,
    ModelCriterionReading,
)
from omnimarket.models.readings_owed import ModelReadingOwed
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumFalsifierKind,
    EnumLabReadingHold,
    ModelChangeContainment,
    ModelCriterionFalsifier,
    ModelEligibility,
    ModelLabReadingHold,
    ModelMergedChange,
    ModelMergedState,
    ModelTicketEvidence,
)

# The package __init__ imports the eligibility rule inside the Temporal workflow sandbox; these run git.
with workflow.unsafe.imports_passed_through():
    from omnimarket.handlers.handler_own_checkout import (
        named_unread,
        remote_ref,
    )
    from omnimarket.handlers.install_file_list import SupersetError, git
    from omnimarket.handlers.runtime_proof_close_rules import (
        GitRevisionContainment,
    )
    from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
        clone_path,
        readable_clone,
    )

# Holds under which no reading can name its repositories: the merge state itself stands in the way.
_NOT_OWED = frozenset(
    {EnumLabReadingHold.CHANGES_UNREAD, EnumLabReadingHold.NO_MERGED_CHANGE}
)


def lab_reading_labels(
    falsifiers: Sequence[ModelCriterionFalsifier],
) -> tuple[str, ...]:
    return tuple(f.label for f in falsifiers if f.kind is EnumFalsifierKind.LAB_READING)


@dataclass(frozen=True)
class LabJudgment:
    labels: tuple[str, ...] = ()
    answered: tuple[str, ...] = ()
    answers: tuple[str, ...] = ()
    holds: tuple[ModelLabReadingHold, ...] = ()


def _newest(ev: ModelTicketEvidence, label: str) -> ModelCriterionReading | None:
    """The newest reading of this ticket and label; of two taken at one time, the one that is not met."""
    found = [
        r for r in ev.readings or () if r.ticket_id == ev.ticket_id and r.label == label
    ]
    if not found:
        return None
    return max(
        found,
        key=lambda r: (
            r.read_at,
            r.verdict is not EnumReadingVerdict.MET,
            r.model_dump_json(),
        ),
    )


def _hold_of(
    ev: ModelTicketEvidence, label: str, reading: ModelCriterionReading | None
) -> tuple[EnumLabReadingHold, str] | None:
    if ev.readings_error:
        return (
            EnumLabReadingHold.READINGS_UNREAD,
            f"the lab readings could not be read ({ev.readings_error})",
        )
    if ev.readings is None:
        return EnumLabReadingHold.NO_SOURCE, "no source of readings is declared"
    if reading is None:
        return (
            EnumLabReadingHold.NO_READING,
            "there is no lab reading of this requirement",
        )
    if reading.criterion_hash != ev.criterion_hashes.get(label):
        return (
            EnumLabReadingHold.OLDER_TEXT,
            "the newest lab reading is of an older text of the requirement",
        )
    if reading.verdict is EnumReadingVerdict.NOT_MET:
        return (
            EnumLabReadingHold.NOT_MET,
            "the newest lab reading's verdict is not met",
        )
    if reading.verdict is not EnumReadingVerdict.MET:
        return (
            EnumLabReadingHold.READER_COULD_NOT_READ,
            "the newest lab reading says its reader could not read it",
        )
    return _change_hold(ev, reading)


def _change_hold(
    ev: ModelTicketEvidence, reading: ModelCriterionReading
) -> tuple[EnumLabReadingHold, str] | None:
    """What the ticket's merged changes hold against a met reading of the current text."""
    if ev.merged_changes is None:
        return (
            EnumLabReadingHold.CHANGES_UNREAD,
            f"the ticket's merged changes could not be read{named_unread(ev.unread_clones)}",
        )
    if not ev.merged_changes:
        return (
            EnumLabReadingHold.NO_MERGED_CHANGE,
            "none of the ticket's merged changes was found, so no revision can be checked",
        )
    revisions = {r.repository: r.commit for r in reading.revisions}
    unnamed = sorted(
        {c.repository for c in ev.merged_changes if c.repository not in revisions}
    )
    if unnamed:
        return (
            EnumLabReadingHold.NO_REVISION,
            f"the lab reading names no revision of {', '.join(unnamed)}",
        )
    contained = {
        (c.repository, c.commit, c.revision): c.contained for c in ev.containments
    }
    lacking: list[str] = []
    unread: list[str] = []
    untimed: list[str] = []
    early: list[str] = []
    for change in ev.merged_changes:
        answer = (
            None
            if change.commit is None
            else contained.get(
                (change.repository, change.commit, revisions[change.repository])
            )
        )
        if answer is False:
            lacking.append(change.name)
        elif answer is None:
            unread.append(change.name)
        if change.merged_at is None:
            untimed.append(change.name)
        elif not reading.reader_started_at > change.merged_at:
            early.append(change.name)
    for names, reason, words in (
        (
            lacking,
            EnumLabReadingHold.REVISION_LACKS_CHANGE,
            "the revision the lab reading names lacks the merged change",
        ),
        (
            unread,
            EnumLabReadingHold.CONTAINMENT_UNREAD,
            "containment could not be read for",
        ),
        (
            untimed,
            EnumLabReadingHold.MERGE_TIME_UNREAD,
            "the merge time could not be read for",
        ),
        (
            early,
            EnumLabReadingHold.READER_STARTED_BEFORE_MERGE,
            "the reader started before the change was merged:",
        ),
    ):
        if names:
            return reason, f"{words} {', '.join(sorted(names))}"
    return None


def judge_lab_readings(ev: ModelTicketEvidence) -> LabJudgment:
    asked = lab_reading_labels(ev.falsifiers)
    labels = tuple(c for c in ev.criteria if c in asked)
    answered: list[str] = []
    answers: list[str] = []
    holds: list[ModelLabReadingHold] = []
    for label in labels:
        reading = _newest(ev, label)
        held = _hold_of(ev, label, reading)
        if held is not None:
            holds.append(
                ModelLabReadingHold(label=label, reason=held[0], detail=held[1])
            )
        elif reading is not None:
            answered.append(label)
            answers.append(
                f"{label} answered by the lab reading of {reading.reader_lane} run {reading.reader_run}"
            )
    return LabJudgment(labels, tuple(answered), tuple(answers), tuple(holds))


def readings_owed(
    ev: ModelTicketEvidence, eligibility: ModelEligibility
) -> tuple[ModelReadingOwed, ...]:
    """The readings owed, when the ticket's open "integrated:" requirements are all that stops it."""
    holds = eligibility.lab_holds
    if not holds or ev.open_prs or len(eligibility.missing) != len(holds):
        return ()
    if any(h.reason in _NOT_OWED for h in holds):
        return ()
    repositories = tuple(sorted({c.repository for c in ev.merged_changes or ()}))
    if not repositories:
        return ()
    return tuple(
        ModelReadingOwed(
            ticket_id=ev.ticket_id,
            label=h.label,
            criterion_hash=ev.criterion_hashes[h.label],
            repositories=repositories,
            criterion_text=ev.criterion_texts.get(h.label, ""),
            merged_changes=tuple(sorted({c.name for c in ev.merged_changes or ()})),
        )
        for h in holds
        if h.label in ev.criterion_hashes
    )


def read_criterion_readings(
    ticket_id: str, publications: Sequence[bytes]
) -> tuple[ModelCriterionReading, ...]:
    """The ticket's readings among ``{"row": {...}}`` publications.

    Raises when a publication cannot be read and may be the ticket's: skipping it would report an unread reading as
    absent, or let an older one stand for a newer one.
    """
    found: list[ModelCriterionReading] = []
    for raw in publications:
        row = json.loads(raw)["row"]
        if row["ticket_id"] == ticket_id:
            # The stored row (OMN-28328) names the label criterion_label and carries two columns of the store.
            if "criterion_label" in row:
                row["label"] = row.pop("criterion_label")
                row.pop("correlation_id", None)
                row.pop("projected_at", None)
            found.append(ModelCriterionReading.model_validate(row))
    return tuple(found)


def _git_log(clone: Path, branch: str) -> list[tuple[str, datetime, str]] | None:
    """(sha, committer time, subject) of each commit on the default branch; None when it cannot be read."""
    try:
        # The shared git call: location variables scrubbed, its own time limit, a failure or timeout raised.
        done = git(clone, "log", remote_ref(branch), "--format=%H%x1f%cI%x1f%s")
        rows = [line.split("\x1f", 2) for line in done.stdout.decode().splitlines()]
        return [(sha, datetime.fromisoformat(at), subject) for sha, at, subject in rows]
    except (SupersetError, ValueError):
        return None


def merged_changes_of(
    ticket_id: str,
    merged_prs: tuple[str, ...] | None,
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> tuple[ModelMergedChange, ...] | None:
    """Every merged change of the ticket: the watcher's merged pull requests and the commits whose subject names it.

    The watcher holds a recent window only, so the clones' whole history is read too. None when either could not be
    read, since a change that was not listed would not be checked.
    """
    if merged_prs is None or home is None or overlay is None:
        return None
    names = re.compile(
        rf"(?<![A-Za-z0-9]){re.escape(ticket_id)}(?![0-9])", re.IGNORECASE
    )
    logs: dict[str, list[tuple[str, datetime, str]]] = {}
    changes: dict[tuple[str, str], ModelMergedChange] = {}
    for repository in overlay.pr_repositories:
        clone = readable_clone(clone_path(home, repository))
        log = _git_log(clone, repository.default_branch)
        if log is None:
            return None
        logs[repository.name] = log
        for sha, at, subject in log:
            if names.search(subject) and not subject.startswith(
                overlay.evidence_subject_prefix
            ):
                changes[(repository.name, sha)] = ModelMergedChange(
                    repository=repository.name,
                    name=f"{repository.name}@{sha[:12]}",
                    commit=sha,
                    merged_at=at,
                )
    for pr in merged_prs:
        name, _, number = pr.partition("#")
        squash = f"(#{number})"
        found = next(
            (row for row in logs.get(name, []) if row[2].rstrip().endswith(squash)),
            None,
        )
        commit = None if found is None else found[0]
        changes[(name, commit or pr)] = ModelMergedChange(
            repository=name,
            name=pr,
            commit=commit,
            merged_at=None if found is None else found[1],
        )
    return tuple(changes[key] for key in sorted(changes))


def containments_of(
    revisions: Sequence[tuple[str, str]],
    changes: Sequence[ModelMergedChange],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> tuple[ModelChangeContainment, ...]:
    """What each (repository, revision) contains of the merged changes, read from the repository's clone."""
    if home is None or overlay is None:
        return ()
    clones = {
        r.name: readable_clone(clone_path(home, r)) for r in overlay.pr_repositories
    }
    asked = sorted(
        {
            (change.repository, change.commit, revision)
            for change in changes
            if change.commit is not None and change.repository in clones
            for repository, revision in revisions
            if repository == change.repository
        }
    )
    return tuple(
        ModelChangeContainment(
            repository=repository,
            commit=commit,
            revision=revision,
            contained=GitRevisionContainment(clones[repository]).contains(
                change_sha=commit, revision=revision
            ),
        )
        for repository, commit, revision in asked
    )


def _tree(clone: Path, revision: str) -> str | None:
    """The tree of a commit; None when the clone does not hold it."""
    try:
        done = git(clone, "rev-parse", "--verify", f"{revision}^{{tree}}")
    except SupersetError:
        return None
    return done.stdout.decode().strip() or None


def merged_states_of(
    revisions: Sequence[tuple[str, str]],
    changes: Sequence[ModelMergedChange],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> tuple[ModelMergedState, ...]:
    """Whether each (repository, revision) is on the base branch or has exactly the files of a merged change."""
    if home is None or overlay is None:
        return ()
    known = {r.name: r for r in overlay.pr_repositories}
    states: list[ModelMergedState] = []
    for repository, revision in sorted(set(revisions)):
        merged: bool | None = None
        commit: str | None = None
        if repository in known:
            clone = readable_clone(clone_path(home, known[repository]))
            merged = GitRevisionContainment(clone).contains(
                change_sha=revision,
                revision=remote_ref(known[repository].default_branch),
            )
            if merged:
                commit = revision
            elif merged is False:
                tree = _tree(clone, revision)
                own = [c.commit for c in changes if c.repository == repository]
                commit = next(
                    (c for c in own if c and tree and _tree(clone, c) == tree), None
                )
                merged = commit is not None if tree else None
        states.append(
            ModelMergedState(
                repository=repository, revision=revision, merged=merged, commit=commit
            )
        )
    return tuple(states)


def read_containments(
    readings: Sequence[ModelCriterionReading],
    changes: Sequence[ModelMergedChange],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> tuple[ModelChangeContainment, ...]:
    """What each revision a met reading names contains, read from the repository's clone."""
    return containments_of(
        [
            (revision.repository, revision.commit)
            for reading in readings
            if reading.verdict is EnumReadingVerdict.MET
            for revision in reading.revisions
        ],
        changes,
        home,
        overlay,
    )


__all__ = [
    "LabJudgment",
    "containments_of",
    "judge_lab_readings",
    "lab_reading_labels",
    "merged_changes_of",
    "merged_states_of",
    "read_containments",
    "read_criterion_readings",
    "readings_owed",
]
