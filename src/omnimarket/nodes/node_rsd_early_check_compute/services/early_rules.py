# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rules of the before-start check of one job (OMN-28584).

It decides nothing about the job: it returns findings and never changes a claim. It reads only the
start papers it is given, so an absent field is never filled from a newer copy. The unbound criteria
and the invalid mapping of a rendered contract are named by ``contract_prerequisite``, the function
the hand-over check calls; no copy of its rule is kept here.
"""

from __future__ import annotations

import re
from collections import Counter

import yaml

from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import contract_delivers
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    doubled_labels,
    requirements_by_label,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyQuestion,
    EnumEarlyVerdict,
    EnumWorkKind,
    ModelBaseControl,
    ModelEarlyCheckResult,
    ModelEarlyFinding,
    ModelStartPapers,
)
from omnimarket.occ_contract_pin import (
    acceptance_criteria_items,
    canonical_ac_label,
    item_text,
    normalise_criterion,
)

# The two job-text lines, in the forms the queue door reads (a test runs both over one table of forms).
# The door's own readers sit in another node's handler, which a node does not import.
_PROVES_LINE = re.compile(
    r"^[ \t]*[-*]?[ \t]*proves:[ \t]*(AC\d+(?:[ \t,]+AC\d+)*)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_APPENDS_LINE = re.compile(
    r"^[ \t]*appends-criterion:[ \t]*(AC\d+(?:[ \t]*,[ \t]*AC\d+)*)\b", re.MULTILINE
)
_FENCE = ("```", "~~~")
_LABEL = re.compile(r"\bAC\d+\b")
# What the YAML loader raises on a paper it cannot read: a bad date, tag value or nesting.
_UNREADABLE = (
    yaml.YAMLError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
)


def _labels(pattern: re.Pattern[str], text: str) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            label.upper()
            for found in pattern.finditer(text)
            for label in _LABEL.findall(found[1])
        )
    )


def _own_lines(job_text: str) -> str:
    """The job's own words: no fenced example and no quoted line."""
    kept: list[str] = []
    fence: str | None = None
    for line in job_text.splitlines():
        marker = line.strip()[:3]
        if marker in _FENCE:
            fence = None if fence == marker else marker if fence is None else fence
        elif fence is None and not line.lstrip().startswith(">"):
            kept.append(line)
    return "\n".join(kept)


def claimed_labels(job_text: str | None) -> tuple[str, ...]:
    """The labels the job's ``proves:`` lines name."""
    return _labels(_PROVES_LINE, job_text or "")


def appended_labels(job_text: str | None) -> tuple[str, ...]:
    """The labels the job's own ``appends-criterion:`` lines name: not fenced, not quoted."""
    return _labels(_APPENDS_LINE, _own_lines(job_text or ""))


def ticket_labels(papers: ModelStartPapers) -> frozenset[str] | None:
    """The labels of the ticket as dispatched; None without its text and its revision."""
    if papers.ticket_text is None or not (papers.ticket_revision or "").strip():
        return None
    return frozenset(requirements_by_label(papers.ticket_text))


def stage_a_contract(papers: ModelStartPapers) -> str | None:
    """The contract stage A reads: the one at the pinned head and no other."""
    return papers.continued_contract if papers.pinned_head is not None else None


def _finding(
    question: EnumEarlyQuestion,
    verdict: EnumEarlyVerdict,
    labels: tuple[str, ...] = (),
    reason: str = "",
) -> ModelEarlyFinding:
    return ModelEarlyFinding(
        question=question, verdict=verdict, labels=labels, reason=reason
    )


def _split_appended(
    question: EnumEarlyQuestion, extras: tuple[str, ...], appended: tuple[str, ...]
) -> list[ModelEarlyFinding]:
    """Label by label: an extra with its own append instruction is pending."""
    pending = tuple(label for label in extras if label in appended)
    rest = tuple(label for label in extras if label not in appended)
    found = []
    if pending:
        found.append(_finding(question, EnumEarlyVerdict.PENDING, pending))
    if rest:
        found.append(_finding(question, EnumEarlyVerdict.CONTRADICTION, rest))
    return found


def judge_sets(
    claimed: tuple[str, ...],
    delivered: tuple[str, ...],
    appended: tuple[str, ...],
    stated_reason: str | None,
) -> list[ModelEarlyFinding]:
    """The claimed set of continued work against the delivered set at the pinned head.

    More, fewer and other labels follow one rule: an appended extra is pending, and any other
    difference is settled by a stated reason. A blank reason is no reason.
    """
    question = EnumEarlyQuestion.CONTINUED_SET
    extras = tuple(label for label in claimed if label not in delivered)
    missing = tuple(label for label in delivered if label not in claimed)
    if not extras and not missing:
        return [_finding(question, EnumEarlyVerdict.AGREES)]
    pending = tuple(label for label in extras if label in appended)
    differing = missing + tuple(label for label in extras if label not in appended)
    found = []
    if differing and stated_reason and stated_reason.strip():
        found.append(
            _finding(question, EnumEarlyVerdict.AGREES, reason="stated reason")
        )
    elif differing:
        found.append(_finding(question, EnumEarlyVerdict.CONTRADICTION, differing))
    if pending:
        found.append(_finding(question, EnumEarlyVerdict.PENDING, pending))
    return found


def repeated_labels(ticket_text: str) -> tuple[str, ...]:
    """The labels the ticket lists more than once with the same words.

    ``doubled_labels`` names a label with two texts; it reads one text once.
    """
    items = acceptance_criteria_items(ticket_text)
    listed = {canonical_ac_label(item) for item in items}
    items += [
        text
        for text in map(item_text, ticket_text.splitlines())
        if text and canonical_ac_label(text) not in listed
    ]
    seen = Counter(
        (canonical_ac_label(item), normalise_criterion(item)) for item in items
    )
    return tuple(label for (label, _), count in seen.items() if label and count > 1)


def duplicate_label(papers: ModelStartPapers) -> list[ModelEarlyFinding]:
    question = EnumEarlyQuestion.DUPLICATE_LABEL
    if ticket_labels(papers) is None:
        return [_finding(question, EnumEarlyVerdict.NOT_SCORABLE)]
    text = papers.ticket_text or ""
    faulty = {*doubled_labels(text), *repeated_labels(text)}
    doubled = tuple(label for label in requirements_by_label(text) if label in faulty)
    if doubled:
        return [_finding(question, EnumEarlyVerdict.CONTRADICTION, doubled)]
    return [_finding(question, EnumEarlyVerdict.AGREES)]


def unknown_label(papers: ModelStartPapers) -> list[ModelEarlyFinding]:
    question = EnumEarlyQuestion.UNKNOWN_LABEL
    known = ticket_labels(papers)
    claimed = claimed_labels(papers.job_text)
    if known is None or not claimed:
        return [_finding(question, EnumEarlyVerdict.NOT_SCORABLE)]
    unknown = tuple(label for label in claimed if label not in known)
    if not unknown:
        return [_finding(question, EnumEarlyVerdict.AGREES)]
    return _split_appended(question, unknown, appended_labels(papers.job_text))


def continued_set(papers: ModelStartPapers) -> list[ModelEarlyFinding]:
    question = EnumEarlyQuestion.CONTINUED_SET
    known = ticket_labels(papers)
    claimed = claimed_labels(papers.job_text)
    if known is None or not claimed:
        return [_finding(question, EnumEarlyVerdict.NOT_SCORABLE)]
    if not papers.continued:
        return [_finding(question, EnumEarlyVerdict.NOT_APPLICABLE)]
    text = stage_a_contract(papers)
    reason = "no pinned head or no readable contract"
    try:
        contract = None if text is None else yaml.safe_load(text)
    except _UNREADABLE as exc:
        contract, reason = None, f"unreadable continued contract: {exc}"
    if not isinstance(contract, dict):
        return [_finding(question, EnumEarlyVerdict.NOT_JUDGED, reason=reason)]
    # An absent delivers list means every criterion of the ticket (contract_delivers).
    delivered = tuple(label.upper() for label in contract_delivers(contract))
    return judge_sets(
        claimed,
        delivered or tuple(sorted(known)),
        appended_labels(papers.job_text),
        papers.stated_reason,
    )


def base_verdict(
    control: ModelBaseControl, papers: ModelStartPapers
) -> EnumEarlyVerdict:
    """Whether a control already true at the base is worth a warning. Never more than that."""
    marked = papers.change_sensitive_labels
    if control.work_kind not in (None, EnumWorkKind.CHANGE):
        return EnumEarlyVerdict.NOT_APPLICABLE
    if marked is None:
        return EnumEarlyVerdict.NOT_JUDGED
    if control.label not in marked:
        return EnumEarlyVerdict.NOT_APPLICABLE
    if (
        control.work_kind is None
        or control.ran_command != control.command
        or papers.base_commit is None
        or control.at_commit != papers.base_commit
        or not control.tests_selected
        or control.exit_code not in (0, 1)
    ):
        return EnumEarlyVerdict.NOT_JUDGED
    if control.exit_code == 0:
        return EnumEarlyVerdict.WARNING
    return EnumEarlyVerdict.AGREES


def base_green(papers: ModelStartPapers) -> list[ModelEarlyFinding]:
    question = EnumEarlyQuestion.BASE_GREEN
    if not papers.controls:
        return [_finding(question, EnumEarlyVerdict.NOT_JUDGED, reason="no control")]
    return [
        _finding(question, base_verdict(control, papers), (control.label,))
        for control in papers.controls
    ]


def rendered_contract(papers: ModelStartPapers) -> list[ModelEarlyFinding]:
    """Stage B: what the hand-over function says about a rendered contract.

    The function answers with its first fault only, so the question it did not reach is not judged.
    """
    unbound = EnumEarlyQuestion.UNBOUND_CRITERIA
    mapping = EnumEarlyQuestion.INVALID_MAPPING
    if papers.rendered_contract is None:
        return [
            _finding(question, EnumEarlyVerdict.NOT_APPLICABLE, reason="none rendered")
            for question in (unbound, mapping)
        ]
    refusal = None
    if papers.ticket_id is not None:
        try:
            refusal = contract_prerequisite(
                papers.ticket_id, papers.rendered_contract, refuse_carried=False
            )
        except _UNREADABLE as exc:
            return [
                _finding(
                    question,
                    EnumEarlyVerdict.NOT_JUDGED,
                    reason=f"unreadable rendered contract: {exc}",
                )
                for question in (unbound, mapping)
            ]
    if papers.ticket_id is None or (
        refusal is not None and "INVALID_CHECK_VALUE_NOT_A_COMMAND" in refusal
    ):
        return [
            _finding(question, EnumEarlyVerdict.NOT_JUDGED, reason=refusal or "")
            for question in (unbound, mapping)
        ]
    if refusal is None:
        return [
            _finding(question, EnumEarlyVerdict.AGREES)
            for question in (unbound, mapping)
        ]
    named = re.search(r"unbound acceptance criteria: (.+)$", refusal)
    if named:
        labels = tuple(label.strip() for label in named[1].split(","))
        return [
            _finding(unbound, EnumEarlyVerdict.CONTRADICTION, labels, refusal),
            _finding(mapping, EnumEarlyVerdict.NOT_JUDGED),
        ]
    return [
        _finding(unbound, EnumEarlyVerdict.NOT_JUDGED),
        _finding(mapping, EnumEarlyVerdict.CONTRADICTION, reason=refusal),
    ]


def ticket_label_findings(
    job_id: str,
    job_text: str | None,
    ticket_text: str | None,
    ticket_revision: str | None,
) -> tuple[ModelEarlyFinding, ...]:
    """The two questions that need only the job's text and the ticket, for a caller that holds no other paper."""
    papers = ModelStartPapers(
        job_id=job_id,
        job_text=job_text,
        ticket_text=ticket_text,
        ticket_revision=ticket_revision,
    )
    return (*duplicate_label(papers), *unknown_label(papers))


def check_early(papers: ModelStartPapers) -> ModelEarlyCheckResult:
    """Stage A over the start papers, the base-control warning, then stage B."""
    return ModelEarlyCheckResult(
        job_id=papers.job_id,
        claimed_labels=claimed_labels(papers.job_text),
        findings=(
            *duplicate_label(papers),
            *unknown_label(papers),
            *continued_set(papers),
            *base_green(papers),
            *rendered_contract(papers),
        ),
    )
