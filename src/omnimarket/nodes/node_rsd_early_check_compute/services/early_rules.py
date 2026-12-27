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

# The two job-text lines, in the forms the queue door reads (a test holds them equal).
_PROVES_LINE = re.compile(
    r"^[ \t]*[-*]?[ \t]*proves:[ \t]*(AC\d+(?:[ \t,]+AC\d+)*)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_APPENDS_LINE = re.compile(
    r"^[ \t]*appends-criterion:[ \t]*(AC\d+(?:[ \t]*,[ \t]*AC\d+)*)\b", re.MULTILINE
)
_FENCED = re.compile(r"(?ms)^[ \t]*```.*?(?:^[ \t]*```[ \t]*$|\Z)")
_LABEL = re.compile(r"\bAC\d+\b")


def _labels(pattern: re.Pattern[str], text: str) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            label.upper()
            for found in pattern.finditer(text)
            for label in _LABEL.findall(found[1])
        )
    )


def claimed_labels(job_text: str | None) -> tuple[str, ...]:
    """The labels the job's ``proves:`` lines name."""
    return _labels(_PROVES_LINE, job_text or "")


def appended_labels(job_text: str | None) -> tuple[str, ...]:
    """The labels the job's own ``appends-criterion:`` lines name: not fenced, not quoted."""
    return _labels(_APPENDS_LINE, _FENCED.sub("", job_text or ""))


def ticket_labels(papers: ModelStartPapers) -> frozenset[str] | None:
    """The labels of the ticket as dispatched; None without its text and its revision."""
    if papers.ticket_text is None or papers.ticket_revision is None:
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
    """The claimed set of continued work against the delivered set at the pinned head."""
    question = EnumEarlyQuestion.CONTINUED_SET
    extras = tuple(label for label in claimed if label not in delivered)
    missing = tuple(label for label in delivered if label not in claimed)
    if not extras and not missing:
        return [_finding(question, EnumEarlyVerdict.AGREES)]
    if not missing:  # more labels: a reason does not widen the claim
        return _split_appended(question, extras, appended)
    if stated_reason and stated_reason.strip():
        return [_finding(question, EnumEarlyVerdict.AGREES, reason="stated reason")]
    pending = tuple(label for label in extras if label in appended)
    rest = tuple(label for label in extras if label not in appended)
    found = [_finding(question, EnumEarlyVerdict.CONTRADICTION, missing + rest)]
    if pending:
        found.append(_finding(question, EnumEarlyVerdict.PENDING, pending))
    return found


def duplicate_label(papers: ModelStartPapers) -> list[ModelEarlyFinding]:
    question = EnumEarlyQuestion.DUPLICATE_LABEL
    if ticket_labels(papers) is None:
        return [_finding(question, EnumEarlyVerdict.NOT_SCORABLE)]
    doubled = doubled_labels(papers.ticket_text or "")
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
    try:
        contract = None if text is None else yaml.safe_load(text)
    except yaml.YAMLError:
        contract = None
    if not isinstance(contract, dict):
        return [
            _finding(
                question,
                EnumEarlyVerdict.NOT_JUDGED,
                reason="no pinned head or no readable contract",
            )
        ]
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
        refusal = contract_prerequisite(
            papers.ticket_id, papers.rendered_contract, refuse_carried=False
        )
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
