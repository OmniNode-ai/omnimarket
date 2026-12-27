# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The answers of every row, frozen before any class, stop or truth is joined (OMN-28584).

The three existing verdicts are read from their own rules and left as they are; the further recorded
facts narrow only the column written here.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyQuestion,
    EnumEarlyVerdict,
    ModelEarlyFinding,
    ModelStartPapers,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_observed import (
    EnumCheck,
    EnumPhase,
    EnumSignal,
    ModelAnswer,
    ModelAnswers,
    ModelControlExecution,
    ModelManifestEntry,
    ModelObservedRow,
    ModelObserveRequest,
    ModelRenderRecord,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.early_rules import (
    base_green,
    claimed_labels,
    continued_set,
    duplicate_label,
    rendered_contract,
    unknown_label,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_rules import (
    check_local,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.signal_table import (
    LOCAL_SIGNALS,
    VERDICT_SIGNALS,
    combine,
)

Judged = tuple[EnumSignal, tuple[str, ...], dict[str, str]]


class RowSetError(Exception):
    """A row is missing, doubled, unknown or altered; the message names it."""


def _sha(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def input_digest(row: Mapping[str, Any]) -> str:
    """The digest of what a row holds beside its id, so equal inputs share one."""
    return _sha({k: v for k, v in row.items() if k != "row_id"})


def answers_digest(answers: Sequence[ModelAnswer]) -> str:
    return _sha([a.model_dump(mode="json") for a in answers])


def match_rows(expected: Sequence[str], given: Sequence[str], what: str) -> None:
    """Compare two id lists in both directions; either may hold no id twice."""
    for name, ids in (("manifest", expected), (what, given)):
        doubled = sorted(k for k, n in Counter(ids).items() if n > 1)
        if doubled:
            raise RowSetError(f"doubled row in {name}: {', '.join(doubled)}")
    missing = sorted(set(expected) - set(given))
    if missing:
        raise RowSetError(f"row missing from {what}: {', '.join(missing)}")
    unknown = sorted(set(given) - set(expected))
    if unknown:
        raise RowSetError(f"unknown row in {what}: {', '.join(unknown)}")


def match_manifest(
    manifest: Sequence[ModelManifestEntry],
    digests: Sequence[tuple[str, str]],
    what: str,
) -> None:
    match_rows([e.row_id for e in manifest], [row_id for row_id, _ in digests], what)
    frozen = {e.row_id: e.input_digest for e in manifest}
    changed = sorted(r for r, digest in digests if frozen.get(r) != digest)
    if changed:
        raise RowSetError(f"input digest differs in {what}: {', '.join(changed)}")


def _codes(findings: Sequence[ModelEarlyFinding]) -> tuple[str, ...]:
    return tuple(sorted({f"{f.question.value}:{f.verdict.value}" for f in findings}))


def _unscorable(*codes: str) -> Judged:
    return EnumSignal.NOT_SCORABLE, codes, {}


def dispatch_answer(row: ModelObservedRow) -> Judged:
    papers, record = row.papers, row.dispatch
    if papers is None or record is None:
        return _unscorable("NO_DISPATCH_RECORD")
    unread = []
    if not (record.ticket_revision or "").strip():
        unread.append("MISSING_TICKET_REVISION")
    if record.submitted_labels is None:
        unread.append("MISSING_SUBMITTED_LABELS")
    if record.effective_labels is None:
        unread.append("MISSING_EFFECTIVE_LABELS")
    if papers.continued and record.continued_head is None:
        unread.append("MISSING_CONTINUED_HEAD")
    facts = {
        "ticket_revision": json.dumps(record.ticket_revision),
        "submitted_labels": json.dumps(record.submitted_labels),
        "effective_labels": json.dumps(record.effective_labels),
        "continued_head": json.dumps(record.continued_head),
    }
    if unread:
        return EnumSignal.NOT_SCORABLE, tuple(unread), facts
    findings = [
        *duplicate_label(papers),
        *unknown_label(papers),
        *continued_set(papers),
    ]
    approval = record.narrower_approval
    approved = (
        approval is not None
        and bool(approval.reason.strip())
        and approval.superseding_revision == record.ticket_revision
    )
    claimed = set(claimed_labels(papers.job_text))
    signals, codes = [], set()
    for finding in findings:
        narrower = (
            approved
            and finding.question is EnumEarlyQuestion.CONTINUED_SET
            and finding.verdict is EnumEarlyVerdict.CONTRADICTION
            and not claimed & set(finding.labels)
        )
        if narrower:
            signals.append(EnumSignal.CLEAR)
            codes.add("continued_set:approved_narrower")
        else:
            signals.append(VERDICT_SIGNALS[finding.verdict])
            codes.update(_codes([finding]))
    return combine(signals), tuple(sorted(codes)), facts


def not_green(ran: ModelControlExecution) -> bool:
    """One passing test among failing ones is no success at the base."""
    return bool(ran.tests_failed)


def control_answer(row: ModelObservedRow) -> Judged:
    papers = row.papers
    if papers is None:
        return _unscorable("NO_START_PAPERS")
    if not papers.controls:
        return EnumSignal.NOT_JUDGED, _codes(base_green(papers)), {}
    signals, codes = [], set()
    for control, finding in zip(papers.controls, base_green(papers), strict=True):
        ran = next(
            (
                e
                for e in row.executions
                if (e.label, e.command) == (control.label, control.command)
            ),
            None,
        )
        signal = VERDICT_SIGNALS[finding.verdict]
        code = f"base_green:{finding.verdict.value}"
        if ran is not None and ran.preservation:
            signal, code = EnumSignal.EXEMPT, "base_green:preservation"
        elif finding.verdict in (EnumEarlyVerdict.WARNING, EnumEarlyVerdict.AGREES):
            if ran is None or not ran.tests_executed or ran.tests_failed is None:
                signal, code = EnumSignal.NOT_JUDGED, "base_green:execution_unread"
            elif finding.verdict is EnumEarlyVerdict.WARNING and not_green(ran):
                signal, code = EnumSignal.CLEAR, "base_green:not_green"
        signals.append(signal)
        codes.add(code)
    return combine(signals), tuple(sorted(codes)), {}


def _judge_render(row_id: str, render: ModelRenderRecord) -> Judged:
    facts = {
        "ticket_id": render.ticket_id,
        "deliverable": render.deliverable,
        "digest": render.digest,
    }
    if hashlib.sha256(render.text.encode()).hexdigest() != render.digest:
        return EnumSignal.NOT_SCORABLE, ("RENDER_DIGEST_DIFFERS",), facts
    findings = rendered_contract(
        ModelStartPapers(
            job_id=row_id,
            ticket_id=render.ticket_id,
            rendered_contract=render.text,
        )
    )
    signal = combine(VERDICT_SIGNALS[f.verdict] for f in findings)
    return signal, _codes(findings), facts


def render_answers(row: ModelObservedRow) -> list[tuple[EnumPhase, Judged]]:
    """The first complete render, then a correction of it and a render after edits, apart."""
    complete = [r for r in row.renders if r.declared_complete]
    starts = [r for r in complete if not r.after_edit]
    found: list[tuple[EnumPhase, Judged]] = []
    if not starts:
        found.append((EnumPhase.FIRST_RENDER, _unscorable("NO_COMPLETE_RENDER")))
    else:
        first = starts[0]
        same = (first.ticket_id, first.deliverable)
        signal, codes, facts = _judge_render(row.row_id, first)
        if any((r.ticket_id, r.deliverable) != same for r in starts[1:]):
            codes = tuple(sorted({*codes, "OTHER_DELIVERABLE_RENDERED"}))
        found.append((EnumPhase.FIRST_RENDER, (signal, codes, facts)))
        later = [r for r in starts[1:] if (r.ticket_id, r.deliverable) == same]
        if later:
            found.append((EnumPhase.CORRECTION, _judge_render(row.row_id, later[-1])))
    edited = [r for r in complete if r.after_edit]
    if edited:
        found.append((EnumPhase.AFTER_EDIT, _judge_render(row.row_id, edited[-1])))
    return found


def local_answers(row: ModelObservedRow) -> list[tuple[EnumCheck, Judged]]:
    if row.recorded is None:
        missing: Judged = _unscorable("UNREADABLE")
        replay: Judged = (EnumSignal.NOT_JUDGED, ("REPLAY_UNAVAILABLE",), {})
        return [
            (EnumCheck.LOCAL_SCOPE, missing),
            (EnumCheck.LOCAL_EVIDENCE, missing),
            (EnumCheck.BASE_CONTROL, replay),
        ]
    result = check_local(row.recorded)
    facts = {
        "path": result.path,
        "commit": result.commit,
        "sha256": result.sha256 or "",
        "authority": result.authority,
    }
    return [
        (
            EnumCheck(finding.check.value),
            (
                combine(LOCAL_SIGNALS[c] for c in finding.codes),
                tuple(c.value for c in finding.codes),
                facts,
            ),
        )
        for finding in result.findings
    ]


def _row_answers(row: ModelObservedRow, digest: str) -> list[ModelAnswer]:
    judged: list[tuple[EnumCheck, EnumPhase, Judged]] = [
        (EnumCheck.DISPATCH, EnumPhase.DISPATCH, dispatch_answer(row)),
        (EnumCheck.CONTROL, EnumPhase.DISPATCH, control_answer(row)),
    ]
    judged += [(EnumCheck.RENDER, phase, got) for phase, got in render_answers(row)]
    judged += [(check, row.recorded_phase, got) for check, got in local_answers(row)]
    return [
        ModelAnswer(
            row_id=row.row_id,
            input_digest=digest,
            check=check,
            phase=phase,
            signal=signal,
            codes=codes,
            facts=facts,
        )
        for check, phase, (signal, codes, facts) in judged
    ]


def observe(request: ModelObserveRequest) -> ModelAnswers:
    given = [(str(r.get("row_id")), input_digest(r)) for r in request.rows]
    match_manifest(request.manifest, given, "rows")
    answers: list[ModelAnswer] = []
    for raw, (_, digest) in zip(request.rows, given, strict=True):
        answers += _row_answers(ModelObservedRow.model_validate(raw), digest)
    return ModelAnswers(answers=tuple(answers), answers_sha256=answers_digest(answers))
