# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Measure extractor recall and precision per record kind and field, with the one-sided 95 percent upper bound.

Pure: labelled records arrive as typed values. A critical field with fewer than MIN_CRITICAL_INSTANCES labelled
instances is marked unvalidated and is not critical-eligible.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_record_summary_fact_check_compute.fact_extraction import (
    extract_facts,
    record_dates_by_clock,
    record_repo_map,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    ModelExtractionRules,
)

MIN_CRITICAL_INSTANCES = 59
CRITICAL_RECALL_BAR = 1.0
OTHER_RECALL_BAR = 0.95


class ModelLabelledFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str
    entity: str
    attribute: str
    value: str


class ModelLabelledRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    kind: str
    record: str
    facts: tuple[ModelLabelledFact, ...]


class ModelFieldMeasure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    field: str
    critical: bool
    instances: int
    misses: int
    extracted: int
    false_positives: int
    recall: float
    precision: float
    miss_upper_bound: float
    unvalidated: bool


def miss_rate_upper_bound(misses: int, instances: int) -> float:
    """One-sided 95 percent upper bound on the miss rate (exact binomial, by bisection)."""
    if instances == 0:
        return 1.0
    if misses >= instances:
        return 1.0

    def cdf(p: float) -> float:
        total = 0.0
        term = (1.0 - p) ** instances
        for k in range(misses + 1):
            total += term
            term *= (instances - k) / (k + 1) * p / (1.0 - p) if p < 1.0 else 0.0
        return total

    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if cdf(mid) > 0.05:
            lo = mid
        else:
            hi = mid
    return round(hi, 6)


def measure_extraction(
    records: tuple[ModelLabelledRecord, ...], rules: ModelExtractionRules
) -> tuple[ModelFieldMeasure, ...]:
    critical = set(rules.critical_fields)
    tally: dict[tuple[str, str], list[int]] = {}
    for rec in records:
        facts = extract_facts(
            rec.record,
            rules,
            repo_map=record_repo_map(rec.record),
            clock_map=record_dates_by_clock(rec.record),
        )
        got = {(f.field, f.entity, f.attribute, f.value) for f in facts}
        want = {(f.field, f.entity, f.attribute, f.value) for f in rec.facts}
        fields = {k[0] for k in got | want}
        for field in fields:
            for scope in (rec.kind, "all"):
                cell = tally.setdefault((scope, field), [0, 0, 0, 0])
                w = {k for k in want if k[0] == field}
                g = {k for k in got if k[0] == field}
                cell[0] += len(w)
                cell[1] += len(w - g)
                cell[2] += len(g)
                cell[3] += len(g - w)
    out = []
    for (kind, field), (n, miss, ext, fp) in sorted(tally.items()):
        is_critical = field in critical
        out.append(
            ModelFieldMeasure(
                kind=kind,
                field=field,
                critical=is_critical,
                instances=n,
                misses=miss,
                extracted=ext,
                false_positives=fp,
                recall=1.0 if n == 0 else round((n - miss) / n, 6),
                precision=1.0 if ext == 0 else round((ext - fp) / ext, 6),
                miss_upper_bound=miss_rate_upper_bound(miss, n),
                unvalidated=is_critical and n < MIN_CRITICAL_INSTANCES,
            )
        )
    return tuple(out)


def table_violations(
    table: tuple[ModelFieldMeasure, ...], rules: ModelExtractionRules
) -> list[str]:
    """Every cell under its bar, and every thin critical cell not marked unvalidated."""
    critical = set(rules.critical_fields)
    found: list[str] = []
    for m in table:
        bar = CRITICAL_RECALL_BAR if m.field in critical else OTHER_RECALL_BAR
        if m.recall < bar:
            found.append(f"{m.kind}/{m.field}: recall {m.recall} under {bar}")
        thin = m.field in critical and m.instances < MIN_CRITICAL_INSTANCES
        if thin and not m.unvalidated:
            found.append(
                f"{m.kind}/{m.field}: {m.instances} instances, not unvalidated"
            )
    return found


def format_table(table: tuple[ModelFieldMeasure, ...]) -> str:
    rows = [
        "kind | field | critical | n | recall | precision | miss upper bound | unvalidated"
    ]
    rows += [
        f"{m.kind} | {m.field} | {m.critical} | {m.instances} | {m.recall} | {m.precision} | {m.miss_upper_bound} | {m.unvalidated}"
        for m in table
    ]
    return "\n".join(rows)
