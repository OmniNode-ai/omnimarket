# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a second worker's reading answers a requirement no check answers by itself (OMN-28327, OMN-28336).

An "integrated:" requirement is answered by a reading of a running system. A requirement whose words cannot be read
as a test run, or whose named test no passing check covers, is answered by a reading that judges a passing behaviour
check bound to it.

The judging half is pure and reads only the ticket's evidence. The collecting half reads the publications the sources
hand it, the ticket's merged changes and what each read revision contains, and reports what it could not read as
unread, never as absent.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from temporalio import workflow

from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.criterion_reading import (
    EnumReadingVerdict,
    ModelCriterionReading,
)
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    EnumRecordedRunReason,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    BEHAVIOR_PROOF_CLASS,
    answering_checks,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumAuthorshipSource,
    EnumCheckStatus,
    EnumFalsifierKind,
    EnumLabReadingHold,
    EnumReadingKind,
    ModelAuthorshipRead,
    ModelAuthorshipRecord,
    ModelChangeContainment,
    ModelCriterionFalsifier,
    ModelEligibility,
    ModelLabReadingHold,
    ModelMergedChange,
    ModelMergedState,
    ModelReadingOwed,
    ModelRecordedRunNeeded,
    ModelTicketEvidence,
    ModelWorkClaim,
)

# The package __init__ imports the eligibility rule inside the Temporal workflow sandbox; these run git.
with workflow.unsafe.imports_passed_through():
    from omnimarket.events.enum_ledger_row_type import EnumLedgerRowType
    from omnimarket.handlers.install_file_list import SupersetError, git
    from omnimarket.handlers.ledger_row_parser import parse_ledger_row
    from omnimarket.handlers.runtime_proof_close_rules import (
        GitRevisionContainment,
    )
    from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
        clone_path,
    )

# Control lines that show no observation.
_NO_OBSERVATION = frozenset({"none", "n/a", "na", "tbd", "-", "x", "unknown"})

logger = logging.getLogger(__name__)

# The owner and name at the end of a clone's origin address.
_ORIGIN = re.compile(r"[:/](?P<owner>[^/:]+)/(?P<name>[^/]+?)(?:\.git)?/?$")

# Holds under which another reading would not help: the merge state or the work record itself stands in the way.
_NOT_OWED = frozenset(
    {
        EnumLabReadingHold.CHANGES_UNREAD,
        EnumLabReadingHold.NO_MERGED_CHANGE,
        EnumLabReadingHold.WORK_RECORD_UNREAD,
        EnumLabReadingHold.AUTHOR_UNKNOWN,
        EnumLabReadingHold.AUTHORSHIP_UNREAD,
        EnumLabReadingHold.CHECK_RUN_UNKNOWN,
        EnumLabReadingHold.CHECK_REVISION_UNKNOWN,
        EnumLabReadingHold.CHECK_DIGEST_UNKNOWN,
    }
)

# The work record, asked for the CLAIM rows of one ticket and of the named runs. It raises when it cannot be read.
ProtocolWorkRecord = Callable[[str, Sequence[str]], Sequence[ModelWorkClaim]]


def work_claims_of(rows: Iterable[str]) -> tuple[ModelWorkClaim, ...]:
    """The claims among ledger rows, one per ticket of a CLAIM. A row that cannot be typed raises."""
    found: list[ModelWorkClaim] = []
    for row in rows:
        event = parse_ledger_row(row)
        if event.row_type is not EnumLedgerRowType.CLAIM:
            continue
        cells = {cell.key: cell.value for cell in event.cells}
        found.extend(
            ModelWorkClaim(
                ticket_id=ticket,
                lane=event.row_lane or "",
                run=cells.get("run", ""),
                parent=cells.get("parent", ""),
                session=cells.get("session", ""),
                opened_at=event.row_timestamp,
            )
            for ticket in event.tickets
        )
    return tuple(found)


def check_words_digest(words: Sequence[object]) -> str:
    """The digest of the typed, ordered list of a check's exact command bytes; empty for none.

    Nothing is joined, collapsed or cut, so a line break inside one command is not two commands.
    """
    if not words:
        return ""
    typed = json.dumps(
        ["check-words-v2", [str(w) for w in words]],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(typed.encode("utf-8")).hexdigest()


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


def _of_label(ev: ModelTicketEvidence, label: str) -> list[ModelCriterionReading]:
    """The ticket's readings of one label, in the order they were stored."""
    return [
        r for r in ev.readings or () if r.ticket_id == ev.ticket_id and r.label == label
    ]


def _newest(ev: ModelTicketEvidence, label: str) -> ModelCriterionReading | None:
    """The reading of this ticket and label that was stored last, whatever time it says it was read at."""
    found = _of_label(ev, label)
    return found[-1] if found else None


def change_revision(changes: Sequence[ModelMergedChange]) -> str:
    """The merged changes a read of who authored is made for, in one fixed wording; empty for none."""
    return ",".join(sorted(f"{c.repository}@{c.commit or c.name}" for c in changes))


def _identity_hold(
    ev: ModelTicketEvidence, reading: ModelCriterionReading
) -> tuple[EnumLabReadingHold, str] | None:
    """Why the work record does not show that the reader is another worker than the author."""
    if ev.work_claims is None:
        return (
            EnumLabReadingHold.WORK_RECORD_UNREAD,
            ev.work_claims_error or "no work record is declared",
        )

    reader_claims = [c for c in ev.work_claims if c.run == reading.reader_run]
    if not reader_claims:
        return (
            EnumLabReadingHold.READER_UNKNOWN,
            "the reader's run has no CLAIM in the work record",
        )
    reader_lanes = {c.lane for c in reader_claims}
    if len(reader_lanes) > 1:
        return (
            EnumLabReadingHold.READER_UNKNOWN,
            "the reader's run is claimed by more than one lane",
        )

    merged_times = [
        c.merged_at for c in (ev.merged_changes or ()) if c.merged_at is not None
    ]
    if not merged_times:
        return None
    return _author_hold(ev, reader_claims, max(merged_times))


def _author_hold(
    ev: ModelTicketEvidence, readers: Sequence[ModelWorkClaim], last: datetime
) -> tuple[EnumLabReadingHold, str] | None:
    """Whether the reader is, or may be, one of the workers that authored the change."""
    record = ev.authorship
    reader_runs = {c.run for c in readers}
    reader_lanes = {c.lane for c in readers}
    unread = unread_authorship(
        record,
        ticket_id=ev.ticket_id,
        revision=change_revision(ev.merged_changes or ()),
        last_merge=last,
        decided_at=ev.decided_at,
        max_age_s=ev.authorship_read_max_age_s,
    )
    reading_only: set[str] = set()
    if record is not None and not unread:
        # A claim is no authorship only when it closed on a reading and the change holds no commit of its run.
        reading_only = (
            set(record.reading_only_runs)
            - _names_of(record, EnumAuthorshipSource.CHANGE_COMMITTERS)
            - _names_of(record, EnumAuthorshipSource.READER_CLOSING_ROW)
            # The reader's own claim from before the merge stays an author's, whatever its closing row says.
            - reader_runs
        )

    # Every claim of the ticket is an author's, whenever it was made, except the claim the reading's own run opened
    # after the last merge: that is the reading job itself.
    author_claims = [
        c
        for c in ev.work_claims or ()
        if c.ticket_id == ev.ticket_id
        and c.run not in reading_only
        and (c.run not in reader_runs or c.opened_at <= last)
    ]
    if not author_claims:
        return (
            EnumLabReadingHold.AUTHOR_UNKNOWN,
            "no author of the change is recorded: no CLAIM of the ticket but the reading's own",
        )

    is_author = (
        EnumLabReadingHold.READER_IS_AUTHOR,
        "the reader is an author of the change",
    )
    if reader_runs & {c.run for c in author_claims} or reader_lanes & {
        c.lane for c in author_claims
    }:
        return is_author

    reader_names = (
        reader_runs | reader_lanes | {c.session for c in readers if c.session}
    )
    proposers = _names_of(record, EnumAuthorshipSource.CONTRACT_PROPOSERS)
    if reader_names & proposers:
        return (
            EnumLabReadingHold.READER_PROPOSED_BINDING,
            "the reader proposed the binding it judges",
        )
    if reader_names & (
        _names_of(record, EnumAuthorshipSource.CHANGE_COMMITTERS)
        | _names_of(record, EnumAuthorshipSource.VERDICT_COMMENTERS)
        | _names_of(record, EnumAuthorshipSource.READER_CLOSING_ROW)
    ):
        return is_author

    shares = EnumLabReadingHold.READER_SHARES_AUTHOR_SESSION
    words = "the reader shares the session of an author"
    author_own = {name for c in author_claims for name in (c.lane, c.session) if name}
    author_parents = {c.parent for c in author_claims if c.parent}
    reader_own = reader_lanes | {c.session for c in readers if c.session}
    reader_parents = {c.parent for c in readers if c.parent}
    # The reader is the author's session, or a job of an author's lane or session.
    if reader_own & (author_own | author_parents) or reader_parents & author_own:
        return shares, f"{words}: another job of it, or the session itself"
    if not reader_parents:
        return (
            EnumLabReadingHold.READER_UNKNOWN,
            "the reader cannot be looked up: the CLAIM of its run names no parent session",
        )
    named = proposers | _names_of(record, EnumAuthorshipSource.CHANGE_COMMITTERS)
    named |= _names_of(record, EnumAuthorshipSource.VERDICT_COMMENTERS)
    if reader_parents & named:
        parent = ", ".join(sorted(reader_parents & named))
        return shares, f"{words}: its parent {parent} is named as an author"
    # A shared parent alone makes nobody an author. Nothing is waived: what was not read holds, and the reader
    # needs its own closing row showing that it only read.
    if unread:
        limit = (
            f" ({ev.authorship_read_limit_error})"
            if ev.authorship_read_limit_error
            else ""
        )
        return (
            EnumLabReadingHold.AUTHORSHIP_UNREAD,
            f"who authored is not all read, not read: {', '.join(unread)}{limit}",
        )
    if record is None or reader_runs - set(record.reading_only_runs):
        return (
            EnumLabReadingHold.READER_UNKNOWN,
            "no closing row of the reader for this ticket shows that it only read",
        )
    return None


def _names_of(
    record: ModelAuthorshipRecord | None, source: EnumAuthorshipSource
) -> set[str]:
    """Whom the reads of one source name; a partial read still counts against the reader."""
    if record is None:
        return set()
    return {n for r in record.reads if r.source is source for n in r.names}


def unread_authorship(
    record: ModelAuthorshipRecord | None,
    *,
    ticket_id: str,
    revision: str,
    last_merge: datetime,
    decided_at: datetime | None,
    max_age_s: int | None,
) -> tuple[str, ...]:
    """The sources not read for this ticket and these merged changes, by name (OMN-28563).

    A source is read only when it has a read and each of its reads is complete, for this ticket, at this revision,
    no later than the decision and no earlier than the later of the last merge and the stored limit before the
    decision. With no decision time, limit or revision nothing is read.
    """
    all_sources = tuple(source.value for source in EnumAuthorshipSource)
    if record is None or decided_at is None or max_age_s is None or revision == "":
        return all_sources
    floor = max(last_merge, decided_at - timedelta(seconds=max_age_s))
    unread: list[str] = []
    for source in EnumAuthorshipSource:
        reads = [read for read in record.reads if read.source == source]
        if not reads or not all(
            read.complete
            and read.ticket_id == ticket_id
            and read.revision == revision
            and floor <= read.read_at <= decided_at
            for read in reads
        ):
            unread.append(source.value)
    return tuple(unread)


def _control_hold(
    reading: ModelCriterionReading,
) -> tuple[EnumLabReadingHold, str] | None:
    """Why the reading does not show that its check can fail: two observations judged by the one expectation."""
    command, line = reading.control_command.strip(), reading.control_line.strip()
    if not command or not line or line.lower() in _NO_OBSERVATION:
        return (
            EnumLabReadingHold.NO_CONTROL,
            "the newest lab reading has no control: no run shown where the requirement does not hold",
        )
    if reading.expected.satisfied_by(line):
        return (
            EnumLabReadingHold.CONTROL_PASSES,
            "the control also satisfies the expectation, so the check is not shown able to fail",
        )
    return None


def _join_hold(
    ev: ModelTicketEvidence, reading: ModelCriterionReading
) -> tuple[EnumLabReadingHold, str] | None:
    """Whether the readings of one text and check agree.

    A run's last stored reading speaks for it. Two runs that read one revision of one text and disagree leave the
    requirement open, as does a check name that two check results carry and that did not all pass.
    """
    named = [c for c in ev.checks if c.evidence_id == reading.bound_check]
    if len(named) > 1 and any(c.status is not EnumCheckStatus.PASS for c in named):
        return (
            EnumLabReadingHold.AMBIGUOUS_JOIN,
            f"{reading.bound_check} names more than one check result and not all of them passed",
        )
    current = {
        r.reader_run: r
        for r in _of_label(ev, reading.label)
        if r.criterion_hash == reading.criterion_hash
        and r.bound_check == reading.bound_check
    }
    read = set(reading.revisions)
    against = sorted(
        run
        for run, other in current.items()
        if other.verdict is EnumReadingVerdict.NOT_MET and read & set(other.revisions)
    )
    if against:
        return (
            EnumLabReadingHold.AMBIGUOUS_JOIN,
            f"the readings of this revision disagree: run {', '.join(against)} says not met",
        )
    return None


def _check_join_hold(
    ev: ModelTicketEvidence, label: str, reading: ModelCriterionReading
) -> tuple[EnumLabReadingHold, str] | None:
    """A second reading is joined to a check result by run, label, revision and the digest of the check's words.

    Each of the four is wanted from both sides; the label is required of a reading by its model, and of a check
    result by its binding. The text of the requirement is matched before this, by ``criterion_hash``.
    """
    if not reading.check_run:
        return (
            EnumLabReadingHold.READING_NAMES_NO_RUN,
            "the reading names no run of the check",
        )
    if not reading.check_digest:
        return (
            EnumLabReadingHold.READING_NAMES_NO_DIGEST,
            "the reading names no digest of the check's words",
        )
    named = [
        c
        for c in with_recorded_runs(ev).checks
        if c.evidence_id == reading.bound_check and label in c.binds
    ]
    for missing, reason, word in (
        (
            any(not c.run for c in named),
            EnumLabReadingHold.CHECK_RUN_UNKNOWN,
            "run",
        ),
        (
            any(not c.revisions for c in named),
            EnumLabReadingHold.CHECK_REVISION_UNKNOWN,
            "revision",
        ),
        (
            any(not c.words_digest for c in named),
            EnumLabReadingHold.CHECK_DIGEST_UNKNOWN,
            "digest of its words",
        ),
    ):
        if missing:
            return reason, f"the check result carries no {word}"
    read = {(r.repository, r.commit) for r in reading.revisions}
    same_run = [c for c in named if c.run == reading.check_run]
    same_words = [c for c in same_run if c.words_digest == reading.check_digest]
    joined = [c for c in same_words if set(c.revisions) <= read]
    for found, word in (
        (same_run, "another run"),
        (same_words, "other words"),
        (joined, "another revision"),
    ):
        if not found:
            return (
                EnumLabReadingHold.OTHER_CHECK_RUN,
                f"the reading judged {word} of the check",
            )
    if any(len(c.lab_commands) > 1 for c in joined):
        return (
            EnumLabReadingHold.OTHER_CHECK_RUN,
            "the reading judged a recorded run of one of the check's commands, not of all of them",
        )
    origins = dict(ev.repository_origins)
    for check in joined:
        identities = {i.rpartition("/")[2]: i for i in check.repository_identities}
        for name, _ in check.revisions:
            if name not in identities or name not in origins:
                return (
                    EnumLabReadingHold.REPOSITORY_ORIGIN_UNKNOWN,
                    f"the whole name of {name} is not shown: the run or the clone's origin lacks it",
                )
            if identities[name].lower() != origins[name].lower():
                return (
                    EnumLabReadingHold.OTHER_REPOSITORY_ORIGIN,
                    f"the recorded run fetched {identities[name]}, the clone's origin is {origins[name]}",
                )
    if any(c.status is not EnumCheckStatus.PASS for c in joined):
        return (
            EnumLabReadingHold.AMBIGUOUS_JOIN,
            f"{reading.bound_check} did not pass in every result of the run the reading judged",
        )
    return None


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
    if label in ev.readings_tied:
        return (
            EnumLabReadingHold.READINGS_TIED,
            "readings stored at one time disagree, so none of them is the newest",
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
    merge = _merge_hold(ev)
    return (
        merge
        or _identity_hold(ev, reading)
        or _control_hold(reading)
        or _join_hold(ev, reading)
        or _change_hold(ev, reading, ev.merged_changes or ())
    )


def _merge_hold(ev: ModelTicketEvidence) -> tuple[EnumLabReadingHold, str] | None:
    """Why no revision can be checked at all."""
    if ev.merged_changes is None:
        return (
            EnumLabReadingHold.CHANGES_UNREAD,
            "the ticket's merged changes could not be read",
        )
    if not ev.merged_changes:
        return (
            EnumLabReadingHold.NO_MERGED_CHANGE,
            "none of the ticket's merged changes was found, so no revision can be checked",
        )
    return None


def _change_hold(
    ev: ModelTicketEvidence,
    reading: ModelCriterionReading,
    changes: Sequence[ModelMergedChange],
) -> tuple[EnumLabReadingHold, str] | None:
    """What the ticket's merged changes hold against a met reading of the current text.

    Each revision named is on the base branch, or has the tree of a merged change of that repository, and contains
    every merged change.
    """
    revisions = {r.repository: r.commit for r in reading.revisions}
    unnamed = sorted({c.repository for c in changes if c.repository not in revisions})
    if unnamed:
        return (
            EnumLabReadingHold.NO_REVISION,
            f"the lab reading names no revision of {', '.join(unnamed)}",
        )
    contained = {
        (c.repository, c.commit, c.revision): c.contained for c in ev.containments
    }
    states = {(s.repository, s.revision): s for s in ev.merged_states}
    unmerged = sorted(
        f"{repository}@{revision[:12]}"
        for repository, revision in revisions.items()
        if (state := states.get((repository, revision))) is not None
        and state.merged is False
    )
    if unmerged:
        return (
            EnumLabReadingHold.REVISION_NOT_MERGED,
            f"the revision the lab reading names is not merged: {', '.join(unmerged)}",
        )
    lacking: list[str] = []
    unread: list[str] = []
    untimed: list[str] = []
    early: list[str] = []
    for change in changes:
        state = states.get((change.repository, revisions[change.repository]))
        answer = (
            None
            if change.commit is None or state is None or state.commit is None
            else contained.get((change.repository, change.commit, state.commit))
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


def with_recorded_runs(ev: ModelTicketEvidence) -> ModelTicketEvidence:
    """A lab check passes when every label of it has a recorded run that answers, and is otherwise unrun.

    Its detail is then the reason of each label that has none, so it is never reported as failed or passed.
    """
    checks = []
    for check in ev.checks:
        if not check.lab_commands:
            checks.append(check)
            continue
        labels = check.lab_labels
        found = {
            a.label: a for a in ev.recorded_runs if a.evidence_id == check.evidence_id
        }
        reasons = dict.fromkeys(
            found[label].detail if label in found else "no recorded result"
            for label in labels
            if label not in found
            or found[label].reason is not EnumRecordedRunReason.ANSWERED
        )
        if reasons:
            update: dict[str, object] = {
                "status": EnumCheckStatus.NOT_RUN,
                "detail": "; ".join(reasons),
            }
        else:
            # The labels of one check are answered by one unit; where they are not, the check has no one run.
            ran = {
                (
                    found[x].run,
                    found[x].repository,
                    found[x].revision,
                    found[x].repository_identity,
                )
                for x in labels
            }
            run, repository, revision, identity = (
                ran.pop() if len(ran) == 1 else ("", "", "", "")
            )
            update = {
                "status": EnumCheckStatus.PASS,
                "detail": "",
                "test_commands": check.lab_commands,
                "run": run,
                "revisions": ((repository, revision),) if revision else (),
                "repository_identities": (identity,) if identity else (),
                "words_digest": check_words_digest(check.lab_commands),
            }
        checks.append(check.model_copy(update=update))
    return ev.model_copy(update={"checks": tuple(checks)})


def second_reading_checks(ev: ModelTicketEvidence) -> dict[str, tuple[str, ...]]:
    """For each requirement a second reading may answer: the passing checks such a reading may name.

    Those are the requirements the closer cannot read as a test run, or whose named test no passing check covers,
    that a behaviour check which passed in this run is bound to. A falsifier that names a repository admits only a
    check that ran there.
    """
    ev = with_recorded_runs(ev)
    typed = {f.label: f for f in ev.falsifiers}
    found: dict[str, tuple[str, ...]] = {}
    for label in ev.criteria:
        falsifier = typed.get(label)
        if falsifier is None or falsifier.kind is EnumFalsifierKind.LAB_READING:
            continue
        if answering_checks(falsifier, ev.checks) is not None:
            continue
        ids = tuple(
            dict.fromkeys(
                check.evidence_id
                for check in ev.checks
                if check.status is EnumCheckStatus.PASS
                and check.proof_class == BEHAVIOR_PROOF_CLASS
                and label in check.binds
                and (
                    not falsifier.repository
                    or falsifier.repository in check.repositories
                )
            )
        )
        if ids:
            found[label] = ids
    return found


def _second_hold_of(
    ev: ModelTicketEvidence,
    label: str,
    reading: ModelCriterionReading | None,
    checks: tuple[str, ...],
) -> tuple[EnumLabReadingHold, str] | None:
    bound = [c for c in ev.checks if c.evidence_id in checks and label in c.binds]
    lab_ids = {c.evidence_id for c in bound if c.lab_commands}
    named = {c.evidence_id for c in bound} - lab_ids
    # No reading of a check the closer ran itself can count, so it is not asked for.
    closer_only = bool(named) and (
        not lab_ids or (reading is not None and reading.bound_check in named)
    )
    if closer_only and ev.readings_error is None and ev.readings is not None:
        return (
            EnumLabReadingHold.NEEDS_RECORDED_RUN,
            "needs a recorded lab run: a check the closer runs itself gets a new run id on every pass",
        )
    held = _hold_of(ev, label, reading)
    if held is not None or reading is None:
        return held
    if reading.bound_check not in checks:
        return (
            EnumLabReadingHold.CHECK_NOT_NAMED,
            f"the reading names no passing behaviour check bound to it (it may name {', '.join(checks)})",
        )
    unjoined = _check_join_hold(ev, label, reading)
    if unjoined is not None:
        return unjoined
    if ev.contract_changed_at is None:
        return (
            EnumLabReadingHold.CONTRACT_TIME_UNREAD,
            "the last change of the contract file could not be read",
        )
    if not reading.reader_started_at > ev.contract_changed_at:
        return (
            EnumLabReadingHold.READER_STARTED_BEFORE_CONTRACT_CHANGE,
            "the reader started before the last change of the contract file",
        )
    return None


def judge_second_readings(ev: ModelTicketEvidence) -> LabJudgment:
    askable = second_reading_checks(ev)
    answered: list[str] = []
    answers: list[str] = []
    holds: list[ModelLabReadingHold] = []
    for label, checks in askable.items():
        reading = _newest(ev, label)
        held = _second_hold_of(ev, label, reading, checks)
        if held is not None:
            holds.append(
                ModelLabReadingHold(label=label, reason=held[0], detail=held[1])
            )
        elif reading is not None:
            answered.append(label)
            answers.append(
                f"{label} answered by the second reading of {reading.reader_lane} run "
                f"{reading.reader_run} on check {reading.bound_check}"
            )
    return LabJudgment(tuple(askable), tuple(answered), tuple(answers), tuple(holds))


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
    """The readings owed, when requirements a second reading may answer are all that stops the ticket."""
    holds = eligibility.lab_holds
    if not holds or ev.open_prs or len(eligibility.missing) != len(holds):
        return ()
    if any(h.reason in _NOT_OWED for h in holds):
        return ()
    repositories = tuple(sorted({c.repository for c in ev.merged_changes or ()}))
    if not repositories:
        return ()
    askable = second_reading_checks(ev)
    return tuple(
        ModelReadingOwed(
            ticket_id=ev.ticket_id,
            label=h.label,
            criterion_hash=ev.criterion_hashes[h.label],
            repositories=repositories,
            kind=EnumReadingKind.JUDGE_BOUND_TEST
            if h.label in askable
            else EnumReadingKind.READ_RUNNING_SYSTEM,
            checks=askable.get(h.label, ()),
            recorded_runs_needed=_runs_needed(ev, h.label, askable.get(h.label, ())),
        )
        for h in holds
        if h.label in ev.criterion_hashes
    )


def _runs_needed(
    ev: ModelTicketEvidence, label: str, checks: tuple[str, ...]
) -> tuple[ModelRecordedRunNeeded, ...]:
    """What a lab host has to run for the named checks the closer ran itself."""
    return tuple(
        dict.fromkeys(
            ModelRecordedRunNeeded(
                check=check.evidence_id,
                command=command,
                repository=repository,
                revision=revision,
            )
            for check in ev.checks
            if check.evidence_id in checks
            and label in check.binds
            and not check.lab_commands
            for command in check.test_commands
            for repository, revision in check.revisions
        )
    )


def repository_origins(
    home: Path | None, overlay: ModelCloseoutScopeOverlay | None
) -> tuple[tuple[str, str], ...]:
    """Each declared repository and the owner/name of its clone's origin; one that cannot be read is left out."""
    if home is None or overlay is None:
        return ()
    found: list[tuple[str, str]] = []
    for repository in overlay.pr_repositories:
        clone = clone_path(home, repository)
        if not clone.is_dir():
            continue
        try:
            done = git(clone, "config", "--get", "remote.origin.url")
        except SupersetError:
            continue
        whole = _ORIGIN.search(done.stdout.decode().strip())
        if whole and whole.group("name") == repository.name:
            found.append((repository.name, f"{whole.group('owner')}/{repository.name}"))
    return tuple(found)


def read_criterion_readings(
    ticket_id: str, publications: Sequence[bytes]
) -> tuple[ModelCriterionReading, ...]:
    """The ticket's readings among ``{"row": {...}, "stored_at": ...}`` publications, in the order they were stored.

    ``stored_at`` is the source's word on when the row was stored. A row published again keeps the place it was first
    stored at; of two rows stored at one time the one that is not met, then the one without a control, comes last.

    Raises when a publication cannot be read and may be the ticket's: skipping it would report an unread reading as
    absent, or let an older one stand for a newer one.
    """
    stored = _stored_times(ticket_id, publications)
    return tuple(
        sorted(
            stored,
            key=lambda r: (
                stored[r],
                r.verdict is not EnumReadingVerdict.MET,
                _control_hold(r) is not None,
                r.model_dump_json(),
            ),
        )
    )


def read_tied_labels(ticket_id: str, publications: Sequence[bytes]) -> tuple[str, ...]:
    """The labels whose newest stored time carries both a met and a not-met reading."""
    stored = _stored_times(ticket_id, publications)
    tied = []
    for label in sorted({r.label for r in stored}):
        newest = max(at for r, at in stored.items() if r.label == label)
        verdicts = {
            r.verdict for r, at in stored.items() if r.label == label and at == newest
        }
        if {EnumReadingVerdict.MET, EnumReadingVerdict.NOT_MET} <= verdicts:
            tied.append(label)
    return tuple(tied)


def _stored_times(
    ticket_id: str, publications: Sequence[bytes]
) -> dict[ModelCriterionReading, datetime]:
    """Each of the ticket's readings with the time it was first stored."""
    stored: dict[ModelCriterionReading, datetime] = {}
    for raw in publications:
        published = json.loads(raw)
        row = published["row"]
        if row["ticket_id"] != ticket_id:
            continue
        reading = ModelCriterionReading.model_validate(row)
        at = datetime.fromisoformat(published["stored_at"])
        if at.tzinfo is None:
            raise ValueError("stored_at carries its time zone")
        stored[reading] = min(at, stored.get(reading, at))
    return stored


def _git_log(clone: Path, branch: str) -> list[tuple[str, datetime, str]] | None:
    """(sha, committer time, subject) of each commit on the default branch; None when it cannot be read."""
    try:
        # The shared git call: location variables scrubbed, its own time limit, a failure or timeout raised.
        done = git(clone, "log", f"origin/{branch}", "--format=%H%x1f%cI%x1f%s")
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
        clone = clone_path(home, repository)
        log = _git_log(clone, repository.default_branch) if clone.is_dir() else None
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


def _contract_files(
    ticket_id: str,
    contract_ref: str | None,
    check_ids: Sequence[str],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> list[tuple[Path, str, str]] | None:
    """(clone, branch, file) of each contract of the ticket behind the verifier's run; None when one has no clone.

    ``contract_ref`` is ``<owner>/<repo>@<sha>:<path>``. A check id ``<repo>:<id>`` says that repository holds a
    contract of the ticket too.
    """
    if contract_ref is None or home is None or overlay is None:
        return None
    where, _, rest = contract_ref.partition("@")
    path = rest.partition(":")[2]
    name = where.rstrip("/").rpartition("/")[2]
    if not name or not path:
        return None
    files = {(name, path)}
    files.update(
        (repository, f"contracts/{ticket_id}.yaml")
        for repository, separator, _ in (i.partition(":") for i in check_ids)
        if separator
    )
    declared = {r.name: r for r in overlay.pr_repositories}
    found: list[tuple[Path, str, str]] = []
    for repository, file in sorted(files):
        if repository in declared:
            clone = clone_path(home, declared[repository])
            branch = f"origin/{declared[repository].default_branch}"
        elif repository == overlay.evidence_repository:
            clone, branch = home / repository, "origin/HEAD"
        else:
            return None
        found.append((clone, branch, file))
    return found


def contract_changed_at(
    ticket_id: str,
    contract_ref: str | None,
    check_ids: Sequence[str],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> datetime | None:
    """When the ticket's contract files last changed on their default branches; the latest change counts.

    None when any of them could not be read.
    """
    files = _contract_files(ticket_id, contract_ref, check_ids, home, overlay)
    if files is None:
        return None
    times: list[datetime] = []
    for clone, branch, file in files:
        try:
            done = git(clone, "log", "-1", "--format=%cI", branch, "--", file)
            times.append(datetime.fromisoformat(done.stdout.decode().strip()))
        except (SupersetError, ValueError):
            return None
    return max(times)


def contract_proposers(
    ticket_id: str,
    contract_ref: str | None,
    check_ids: Sequence[str],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
    now: datetime,
    revision: str,
) -> ModelAuthorshipRead:
    """The lanes the ticket's contracts name as proposer of a binding; incomplete when one could not be read."""
    files = _contract_files(ticket_id, contract_ref, check_ids, home, overlay)
    names: set[str] = set()
    complete = files is not None
    for clone, branch, file in files or ():
        try:
            head = git(clone, "rev-parse", "--verify", branch).stdout.decode().strip()
            text = git(clone, "show", f"{head}:{file}").stdout.decode()
            document = yaml.safe_load(text)
            context = document.get("context") or {}
            for bindings in (context.get("ac_binding_provenance") or {}).values():
                names.update(
                    str(b["proposed_by"]).removeprefix("lane=") for b in bindings
                )
        except Exception as exc:
            logger.warning(
                "%s: contract proposers unread: %s", ticket_id, type(exc).__name__
            )
            complete = False
    return ModelAuthorshipRead(
        source=EnumAuthorshipSource.CONTRACT_PROPOSERS,
        complete=complete,
        read_at=now,
        ticket_id=ticket_id,
        revision=revision,
        names=tuple(sorted(names)),
    )


def containments_of(
    revisions: Sequence[tuple[str, str]],
    changes: Sequence[ModelMergedChange],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> tuple[ModelChangeContainment, ...]:
    """What each (repository, revision) contains of the merged changes, read from the repository's clone."""
    if home is None or overlay is None:
        return ()
    clones = {r.name: clone_path(home, r) for r in overlay.pr_repositories}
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
            clone = clone_path(home, known[repository])
            merged = GitRevisionContainment(clone).contains(
                change_sha=revision,
                revision=f"origin/{known[repository].default_branch}",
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


def read_merged_states(
    readings: Sequence[ModelCriterionReading],
    changes: Sequence[ModelMergedChange],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> tuple[ModelMergedState, ...]:
    """Whether each revision a met reading names is merged."""
    return merged_states_of(_met_revisions(readings), changes, home, overlay)


def _met_revisions(
    readings: Sequence[ModelCriterionReading],
) -> list[tuple[str, str]]:
    return [
        (revision.repository, revision.commit)
        for reading in readings
        if reading.verdict is EnumReadingVerdict.MET
        for revision in reading.revisions
    ]


def read_containments(
    states: Sequence[ModelMergedState],
    changes: Sequence[ModelMergedChange],
    home: Path | None,
    overlay: ModelCloseoutScopeOverlay | None,
) -> tuple[ModelChangeContainment, ...]:
    """What the merged commit behind each read revision contains, read from the repository's clone."""
    return containments_of(
        [(s.repository, s.commit) for s in states if s.commit], changes, home, overlay
    )


__all__ = [
    "LabJudgment",
    "ProtocolWorkRecord",
    "change_revision",
    "check_words_digest",
    "containments_of",
    "contract_changed_at",
    "contract_proposers",
    "judge_lab_readings",
    "judge_second_readings",
    "lab_reading_labels",
    "merged_changes_of",
    "merged_states_of",
    "read_containments",
    "read_criterion_readings",
    "read_merged_states",
    "read_tied_labels",
    "readings_owed",
    "repository_origins",
    "second_reading_checks",
    "unread_authorship",
    "with_recorded_runs",
    "work_claims_of",
]
