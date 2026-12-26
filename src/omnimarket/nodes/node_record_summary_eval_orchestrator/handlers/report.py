# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the JSON report from validated cells and render Markdown from it."""

from __future__ import annotations

from collections import defaultdict

from omnimarket.handlers.stats_wilson import wilson_interval
from omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.estimator import (
    bootstrap_distribution,
    lower_quantile,
    upper_quantile,
    weighted_estimate,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.matrix import (
    evaluated_records,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.savings import (
    build_savings_sentence,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_request import (
    ModelEvalArm,
    ModelEvalCell,
    ModelEvalRecord,
    ModelKindPlan,
    ModelRecordSummaryEvalRequest,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_result import (
    NOT_MEASURED,
    RANKING_NOT_RUN,
    Measured,
    MeasuredUsd,
    ModelArmReport,
    ModelEvalReport,
    ModelExcludedCell,
    ModelFalseAccept,
    ModelKindReport,
    ModelPairedDifference,
    ModelRanking,
    ModelRateColumn,
    ModelSampleSize,
)

_DRIFT_POINTS = 0.10


def _column(count: int, n: int) -> ModelRateColumn:
    low, high = wilson_interval(count, n)
    return ModelRateColumn(count=count, n=n, wilson_low=low, wilson_high=high)


def _total(values: list[int | None]) -> Measured:
    known = [v for v in values if v is not None]
    if not values or len(known) != len(values):
        return NOT_MEASURED
    return sum(known)


def _cost(arm: ModelEvalArm, tokens_in: Measured, tokens_out: Measured) -> MeasuredUsd:
    if (
        arm.usd_per_1k_input is None
        or arm.usd_per_1k_output is None
        or isinstance(tokens_in, str)
        or isinstance(tokens_out, str)
    ):
        return NOT_MEASURED
    return (
        tokens_in * arm.usd_per_1k_input + tokens_out * arm.usd_per_1k_output
    ) / 1000


def _arm_report(
    request: ModelRecordSummaryEvalRequest,
    arm: ModelEvalArm,
    cells: list[ModelEvalCell],
) -> ModelArmReport:
    first = [c for c in cells if c.replicate == 1]
    n = len(first)
    labels = request.hand_labels
    errors = {
        (x.record_sha256, x.arm_id): x.critical_error
        for x in (labels.labels if labels else ())
    }
    labelled = [
        errors[(c.record_sha256, c.arm_id)]
        for c in first
        if c.shipped and (c.record_sha256, c.arm_id) in errors
    ]
    tokens_in = _total([c.input_tokens for c in cells])
    tokens_out = _total([c.output_tokens for c in cells])
    return ModelArmReport(
        arm_id=arm.arm_id,
        stratum=arm.stratum,
        raw_strict_pass=_column(sum(c.raw_strict_pass for c in first), n),
        accept_rate=_column(sum(c.accepted for c in first), n),
        shipped=_column(sum(c.shipped for c in first), n),
        false_accept=ModelFalseAccept(
            source="hand_labels",
            label_file_id=labels.label_file_id if labels else None,
            numerator=sum(labelled),
            denominator=len(labelled),
        ),
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        reasoning_tokens=_total([c.reasoning_tokens for c in cells]),
        cache_read_tokens=_total([c.cache_read_tokens for c in cells]),
        cache_write_tokens=_total([c.cache_write_tokens for c in cells]),
        cost_usd=_cost(arm, tokens_in, tokens_out),
        cells=n,
        attempts=sum(c.attempts for c in cells),
        replicate_cells=len(cells) - n,
    )


def _difference(
    request: ModelRecordSummaryEvalRequest,
    records: list[ModelEvalRecord],
    incumbent: ModelEvalArm,
    arm: ModelEvalArm,
    outcome: dict[tuple[str, str], int],
) -> ModelPairedDifference | None:
    manifest = request.manifest
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    deltas: list[int] = []
    for record in records:
        key = record.record_sha256
        if (key, arm.arm_id) not in outcome or (key, incumbent.arm_id) not in outcome:
            continue
        delta = outcome[(key, arm.arm_id)] - outcome[(key, incumbent.arm_id)]
        deltas.append(delta)
        totals[record.cluster_id][0] += record.weight * delta
        totals[record.cluster_id][1] += record.weight
    if not deltas:
        return None
    clusters = [(s, w) for s, w in totals.values()]
    distribution = bootstrap_distribution(
        clusters, resamples=manifest.resamples, seed=manifest.seed
    )
    alpha = manifest.familywise_alpha / max(
        1, sum(a.is_candidate for a in manifest.arms)
    )
    adjusted = lower_quantile(distribution, alpha)
    return ModelPairedDifference(
        arm_id=arm.arm_id,
        incumbent_arm_id=incumbent.arm_id,
        pairs=len(deltas),
        clusters=len(clusters),
        wins=sum(d > 0 for d in deltas),
        losses=sum(d < 0 for d in deltas),
        estimate=weighted_estimate(clusters),
        two_sided_low=lower_quantile(distribution, 0.025),
        two_sided_high=upper_quantile(distribution, 0.975),
        adjusted_alpha=alpha,
        adjusted_one_sided_low=adjusted,
        non_inferior=adjusted > -manifest.margin,
    )


def _kind_report(
    request: ModelRecordSummaryEvalRequest,
    plan: ModelKindPlan,
    records: list[ModelEvalRecord],
    cells: list[ModelEvalCell],
) -> ModelKindReport:
    manifest = request.manifest
    hashes = {r.record_sha256 for r in records}
    by_arm: dict[str, list[ModelEvalCell]] = defaultdict(list)
    for cell in cells:
        if cell.record_sha256 in hashes:
            by_arm[cell.arm_id].append(cell)
    arms = [a for a in manifest.arms if a.arm_id in by_arm]
    reports = tuple(_arm_report(request, a, by_arm[a.arm_id]) for a in arms)
    outcome = {
        (c.record_sha256, c.arm_id): int(c.shipped and c.raw_strict_pass)
        for c in cells
        if c.replicate == 1
    }
    incumbent = next((a for a in arms if a.is_incumbent), None)
    differences: list[ModelPairedDifference] = []
    if incumbent is not None:
        for arm in arms:
            if arm is incumbent or arm.stratum != "primary":
                continue
            found = _difference(request, records, incumbent, arm, outcome)
            if found is not None:
                differences.append(found)
    size = ModelSampleSize(
        verdict="inconclusive"
        if plan.required_size > plan.execution_cap
        or plan.available_count < plan.required_size
        else "sufficient",
        required=plan.required_size,
        cap=plan.execution_cap,
        available=plan.available_count,
    )
    routable = tuple(
        sorted({b.backend_id for b in plan.routable_backends if b.healthy})
    )
    if manifest.d3_answered and len(routable) >= 2:
        shipped = {r.arm_id: r.shipped.count for r in reports}
        ranked = [
            a.arm_id
            for a in arms
            if a.stratum == "primary" and a.backend_id in routable
        ]
        ranking = ModelRanking(
            status="ranked",
            arm_ids=tuple(sorted(ranked, key=lambda i: (-shipped[i], i))),
        )
    else:
        ranking = ModelRanking(status=RANKING_NOT_RUN, arm_ids=())
    candidates = {a.arm_id for a in arms if a.is_candidate}
    decided = [d for d in differences if d.arm_id in candidates]
    if size.verdict == "inconclusive":
        verdict = "inconclusive"
    elif not decided:
        verdict = "no_candidate"
    elif any(d.non_inferior for d in decided):
        verdict = "non_inferior"
    else:
        verdict = "not_non_inferior"
    return ModelKindReport.model_validate(
        {
            "kind": plan.kind,
            "routable_backend_ids": routable,
            "records": len(records),
            "arms": reports,
            "differences": tuple(differences),
            "sample_size": size,
            "ranking": ranking,
            "verdict": verdict,
        }
    )


def _drift_line(records: list[ModelEvalRecord], cells: list[ModelEvalCell]) -> str:
    order = {r.record_sha256: i for i, r in enumerate(records)}
    by_arm: dict[str, list[ModelEvalCell]] = defaultdict(list)
    for cell in cells:
        if cell.replicate == 1:
            by_arm[cell.arm_id].append(cell)
    flagged: list[str] = []
    for arm_id, arm_cells in sorted(by_arm.items()):
        ordered = sorted(arm_cells, key=lambda c: order[c.record_sha256])
        half = len(ordered) // 2
        if not half:
            continue
        first = sum(c.accepted for c in ordered[:half]) / half
        second = sum(c.accepted for c in ordered[half:]) / (len(ordered) - half)
        if abs(second - first) > _DRIFT_POINTS:
            flagged.append(f"{arm_id} {100 * (second - first):+.1f} points")
    found = ", ".join(flagged) if flagged else "none"
    return f"drift: arms whose accept rate moved over 10 points between halves: {found}"


def _noise_line(cells: list[ModelEvalCell]) -> str:
    seen: dict[tuple[str, str], set[bool]] = defaultdict(set)
    repeated: set[tuple[str, str]] = set()
    for cell in cells:
        key = (cell.record_sha256, cell.arm_id)
        seen[key].add(cell.raw_strict_pass)
        if cell.replicate > 1:
            repeated.add(key)
    changed = sum(len(seen[key]) > 1 for key in repeated)
    return (
        f"noise: {changed} of {len(repeated)} repeated record-arm pairs changed "
        "raw strict pass between runs"
    )


def build_report(
    request: ModelRecordSummaryEvalRequest, cells: list[ModelEvalCell]
) -> ModelEvalReport:
    manifest = request.manifest
    records = list(evaluated_records(request))
    kinds = tuple(
        _kind_report(request, plan, of_kind, cells)
        for plan in manifest.kind_plans
        if (of_kind := [r for r in records if r.kind == plan.kind])
    )
    counts = request.savings_counts
    return ModelEvalReport(
        mode=request.mode,
        d3_answered=manifest.d3_answered,
        d4_answered=manifest.d4_answered,
        exclusions=tuple(
            ModelExcludedCell(arm_id=x.arm_id, kind=x.kind, reason=x.reason)
            for x in manifest.exclusions
        ),
        kinds=kinds,
        drift_line=_drift_line(records, cells),
        noise_line=_noise_line(cells),
        savings_sentence=build_savings_sentence(counts) if counts else None,
    )


def _rate(column: ModelRateColumn) -> str:
    return (
        f"{column.count}/{column.n} [{column.wilson_low:.3f}, {column.wilson_high:.3f}]"
    )


def render_markdown(report: ModelEvalReport) -> str:
    lines = [
        "# Record summary evaluation",
        "",
        f"mode: {report.mode}; D3 answered: {report.d3_answered}; "
        f"D4 answered: {report.d4_answered}",
    ]
    lines += [
        f"excluded: {x.arm_id} on {x.kind}: {x.reason}" for x in report.exclusions
    ]
    for kind in report.kinds:
        size = kind.sample_size
        routable = ", ".join(kind.routable_backend_ids) or "none"
        lines += [
            "",
            f"## {kind.kind} ({kind.records} records)",
            "",
            f"routable backends: {routable}",
            f"sample size: {size.verdict} (required {size.required}, cap {size.cap}, "
            f"available {size.available}); verdict: {kind.verdict}",
            "",
            "| arm | raw strict pass | accept rate | shipped | false accept | "
            "input tokens | output tokens | cache read tokens | cost usd |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for arm in kind.arms:
            fa = arm.false_accept
            lines.append(
                f"| {arm.arm_id} | {_rate(arm.raw_strict_pass)} | "
                f"{_rate(arm.accept_rate)} | {_rate(arm.shipped)} | "
                f"{fa.numerator}/{fa.denominator} | {arm.input_tokens} | "
                f"{arm.output_tokens} | {arm.cache_read_tokens} | {arm.cost_usd} |"
            )
        for diff in kind.differences:
            # A sentence is built only from an interval that excludes zero.
            if diff.two_sided_low > 0 or diff.two_sided_high < 0:
                lines.append(
                    f"{diff.arm_id} differs from {diff.incumbent_arm_id} by "
                    f"{100 * diff.estimate:+.1f} points (two-sided 95 percent "
                    f"interval {100 * diff.two_sided_low:+.1f} to "
                    f"{100 * diff.two_sided_high:+.1f}, {diff.pairs} pairs)."
                )
        if kind.ranking.status == "ranked":
            lines.append(f"model ranking: {', '.join(kind.ranking.arm_ids)}")
        else:
            lines.append(kind.ranking.status)
    lines += ["", report.drift_line, report.noise_line]
    if report.savings_sentence:
        lines.append(report.savings_sentence)
    return "\n".join(lines) + "\n"
