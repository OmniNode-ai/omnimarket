# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily comparison report: the day's shadow records left-joined to the snapshot's failed check attempts.

Every row is one attempt and names who answered it. An attempt with no controller decision is pending; a refused
answer and an attempt with no prediction are outside agreement. Every row stays in the coverage denominator.
"""

import sqlite3
from collections import Counter
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC
from pathlib import Path

from omnimarket.models.ci_red_shadow import (
    EnumCiRedShadowDecider,
    EnumCiRedTrialClass,
    ModelCiRedShadowRecord,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    EnumCiRedShadowRowStatus,
    ModelCiRedShadowChangedCase,
    ModelCiRedShadowClassAgreement,
    ModelCiRedShadowReport,
    ModelCiRedShadowReportRequest,
    ModelCiRedShadowRow,
    ModelCiRedSnapshotAttempt,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.shadow_store import (
    RECORDS_DDL,
    load_overlay,
)

_COMPARED = (EnumCiRedShadowRowStatus.AGREED, EnumCiRedShadowRowStatus.DISAGREED)


def read_records() -> tuple[ModelCiRedShadowRecord, ...]:
    path = Path(load_overlay().projection_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(RECORDS_DDL)
        stored = conn.execute(
            "SELECT record FROM ci_red_shadow_records ORDER BY record_key"
        ).fetchall()
    return tuple(ModelCiRedShadowRecord.model_validate_json(r[0]) for r in stored)


class HandlerCiRedShadowReport:
    """Renders one day's report from the projection and the request's snapshot."""

    def handle(self, request: ModelCiRedShadowReportRequest) -> ModelCiRedShadowReport:
        stored = read_records()
        attempts = {a.attempt_key(): a for a in request.attempts}
        answers: dict[tuple[str, int, str, str, int, int], ModelCiRedShadowRecord] = {}
        # Oldest first, so the newest answer of an attempt is the one that stays.
        for record in sorted(stored, key=lambda r: (r.emitted_at, r.record_key)):
            on_day = record.emitted_at.astimezone(UTC).date() == request.report_date
            if not on_day and record.attempt_key() not in attempts:
                continue
            answers[record.attempt_key()] = record
            attempts.setdefault(
                record.attempt_key(),
                ModelCiRedSnapshotAttempt(
                    repo=record.repo,
                    pr=record.pr,
                    head_sha=record.head_sha,
                    check_name=record.check_name,
                    job_id=record.job_id,
                    run_attempt=record.run_attempt,
                ),
            )
        rows = tuple(
            self._row(attempts[key], answers.get(key)) for key in sorted(attempts)
        )
        return self._report(request, rows, list(answers.values()))

    @staticmethod
    def _row(
        attempt: ModelCiRedSnapshotAttempt, record: ModelCiRedShadowRecord | None
    ) -> ModelCiRedShadowRow:
        decider = record.decider if record else EnumCiRedShadowDecider.NONE
        predicted = record.predicted_class if record else None
        if attempt.controller_label is None:
            status = EnumCiRedShadowRowStatus.PENDING
        elif decider is EnumCiRedShadowDecider.REFUSED:
            status = EnumCiRedShadowRowStatus.REFUSED
        elif predicted is None:
            status = EnumCiRedShadowRowStatus.NO_PREDICTION
        elif predicted is attempt.controller_label:
            status = EnumCiRedShadowRowStatus.AGREED
        else:
            status = EnumCiRedShadowRowStatus.DISAGREED
        return ModelCiRedShadowRow(
            **attempt.model_dump(),
            decider=decider,
            predicted_class=predicted,
            confident=record.confident if record else False,
            status=status,
        )

    def _report(
        self,
        request: ModelCiRedShadowReportRequest,
        rows: tuple[ModelCiRedShadowRow, ...],
        records: Sequence[ModelCiRedShadowRecord],
    ) -> ModelCiRedShadowReport:
        statuses = Counter(r.status for r in rows)
        compared = [r for r in rows if r.status in _COMPARED]
        confident = [r for r in rows if r.confident]
        confident_compared = [r for r in confident if r.status in _COMPARED]
        resolved = [r for r in confident if r.resolved_label is not None]
        correct = sum(r.predicted_class is r.resolved_label for r in resolved)
        agreed = statuses[EnumCiRedShadowRowStatus.AGREED]
        confident_agreed = sum(
            r.status is EnumCiRedShadowRowStatus.AGREED for r in confident_compared
        )
        by_class = tuple(
            ModelCiRedShadowClassAgreement(
                label=label,
                compared=sum(r.controller_label is label for r in compared),
                agreed=sum(
                    r.controller_label is label
                    and r.status is EnumCiRedShadowRowStatus.AGREED
                    for r in compared
                ),
            )
            for label in EnumCiRedTrialClass
        )
        link = load_overlay().case_link_template
        changed = tuple(
            ModelCiRedShadowChangedCase(
                **ModelCiRedSnapshotAttempt.model_validate(
                    r.model_dump(include=set(ModelCiRedSnapshotAttempt.model_fields))
                ).model_dump(),
                predicted_class=r.predicted_class,
                link=link.format(**r.model_dump()),
            )
            for r in rows
            if r.status is EnumCiRedShadowRowStatus.DISAGREED
            and r.predicted_class is not None
        )
        coverage = f"{len(confident)}/{len(rows)}"
        confident_agreement = f"{confident_agreed}/{len(confident_compared)}"
        accuracy = f"{correct}/{len(resolved)}"
        lines = [
            f"# Red-check shadow report {request.report_date}",
            "",
            f"- eligible attempts: {len(rows)}",
            f"- agreed: {agreed}, disagreed: {statuses[EnumCiRedShadowRowStatus.DISAGREED]},"
            f" pending: {statuses[EnumCiRedShadowRowStatus.PENDING]},"
            f" refused: {statuses[EnumCiRedShadowRowStatus.REFUSED]},"
            f" no prediction: {statuses[EnumCiRedShadowRowStatus.NO_PREDICTION]}",
            f"- agreement (all compared rows): {_ratio(agreed, len(compared))}",
            f"- coverage (confident over eligible): {_ratio(len(confident), len(rows))}",
            f"- agreement on confident rows: {_ratio(confident_agreed, len(confident_compared))}",
            f"- resolved accuracy on confident rows: {_ratio(correct, len(resolved))}",
            f"- latency ms: {_latency(records)}",
            "",
            "## Agreement by controller class",
            "",
            "| class | compared | agreed |",
            "|---|---|---|",
            *(f"| {c.label} | {c.compared} | {c.agreed} |" for c in by_class),
            "",
            "## Refusals",
            "",
            *_refusals(records),
            "",
            "## Would have changed",
            "",
            *(
                f"- {_name(c)}: model {c.predicted_class}, controller {c.controller_label},"
                f" resolved {c.resolved_label or 'unresolved'} ({c.link})"
                for c in changed
            ),
            *([] if changed else ["- none"]),
            "",
            "## Rows",
            "",
            "| attempt | decider | predicted | controller | resolved | confident | status |",
            "|---|---|---|---|---|---|---|",
            *(
                f"| {_name(r)} | {r.decider} | {r.predicted_class or '-'} |"
                f" {r.controller_label or '-'} | {r.resolved_label or '-'} |"
                f" {'yes' if r.confident else 'no'} | {r.status} |"
                for r in rows
            ),
        ]
        return ModelCiRedShadowReport(
            report_date=request.report_date,
            eligible=len(rows),
            compared=len(compared),
            agreed=agreed,
            disagreed=statuses[EnumCiRedShadowRowStatus.DISAGREED],
            pending=statuses[EnumCiRedShadowRowStatus.PENDING],
            refused=sum(r.decider is EnumCiRedShadowDecider.REFUSED for r in rows),
            no_prediction=statuses[EnumCiRedShadowRowStatus.NO_PREDICTION],
            confident=len(confident),
            confident_compared=len(confident_compared),
            confident_agreed=confident_agreed,
            confident_resolved=len(resolved),
            confident_correct=correct,
            by_class=by_class,
            changed_cases=changed,
            rows=rows,
            markdown="\n".join(lines) + "\n",
            status_row=(
                f"red-check shadow report {request.report_date}: coverage={coverage} "
                f"confident_agreement={confident_agreement} "
                f"confident_resolved_accuracy={accuracy}"
            ),
        )


def _name(attempt: ModelCiRedSnapshotAttempt) -> str:
    return (
        f"{attempt.repo}#{attempt.pr} `{attempt.check_name}`"
        f" job {attempt.job_id} attempt {attempt.run_attempt}"
    )


def _ratio(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.1%})" if whole else f"{part}/{whole} (n/a)"


def _latency(records: Sequence[ModelCiRedShadowRecord]) -> str:
    values = sorted(r.latency_ms for r in records if r.latency_ms is not None)
    if not values:
        return "none recorded"
    # Nearest-rank median: a measured value, never an interpolated one.
    return f"p50 {values[(len(values) - 1) // 2]}, max {values[-1]}, over {len(values)} records"


def _refusals(records: Sequence[ModelCiRedShadowRecord]) -> list[str]:
    reasons = Counter(r.refusal_reason for r in records if r.refusal_reason)
    return [f"- {reason}: {count}" for reason, count in sorted(reasons.items())] or [
        "- none"
    ]
