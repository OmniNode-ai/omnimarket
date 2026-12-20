# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure typed fact check of a record summary against its record (OMN-27665).

Entity, attribute, value tuples are extracted from the record and from the summary with the same rules and compared:
a summary tuple the record does not support is an unsupported fact (a changed value, a swapped entity or attribute,
a changed date), and a critical record tuple the summary does not carry is a dropped fact. A shortened reference
(a bare ``#n``, a bare clock time) is accepted only where the record makes it uniquely resolvable. The caller's
grounding verdicts are read as inputs: an unevaluated mandatory check makes the verdict ``unevaluated``, which is a
refusal, never a pass. The handler reads no settings, no clock and no file.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_extraction_rules import (
    ModelExtractionRules,
    rules_hash,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    ModelFactTuple,
    ModelFailedFact,
    ModelMetricRow,
    ModelRecordSummaryFactCheckRequest,
    ModelRecordSummaryFactCheckResult,
)

MIN_CRITICAL_INSTANCES = 59
NON_CRITICAL_RECALL_BAR = 0.95
_REF = re.compile(r"[A-Za-z0-9_.-]*#\d+")
_TICKET = re.compile(r"OMN-\d+", re.IGNORECASE)
_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w])")
_ID_MASKS = (
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d{2}:\d{2}(?::\d{2})?"),
    _REF,
    _TICKET,
)


def _blank(text: str, span: tuple[int, int]) -> str:
    return text[: span[0]] + " " * (span[1] - span[0]) + text[span[1] :]


def extract_facts(text: str, rules: ModelExtractionRules) -> tuple[ModelFactTuple, ...]:
    """Apply the rules in order; text one field matched is masked from later fields."""
    masked = text
    out: list[ModelFactTuple] = []
    for field in rules.fields:
        spans: list[tuple[int, int]] = []
        for m in re.finditer(field.pattern, masked, re.IGNORECASE):
            gd = {k: v for k, v in m.groupdict().items() if v is not None}
            value = gd.get("value", "")
            if "date" in gd and "time" in gd:
                value = f"{gd['date']}T{gd['time']}"
            if field.fixed_value:
                value = field.fixed_value
            attribute = gd.get("attribute", field.attribute).lower()
            attribute = field.attribute_map.get(attribute, attribute)
            entity = gd.get("entity", field.entity).lower()
            out.append(
                ModelFactTuple(
                    field=field.name,
                    entity=entity,
                    attribute=attribute,
                    value=value.lower(),
                )
            )
            spans.append(m.span())
        for span in spans:
            masked = _blank(masked, span)
    return tuple(out)


def _entity_matches(summary_entity: str, record_entity: str) -> bool:
    if summary_entity == record_entity or record_entity.endswith("/" + summary_entity):
        return True
    return summary_entity.startswith("#") and record_entity.endswith(summary_entity)


def _resolve(
    s: ModelFactTuple, record: Sequence[ModelFactTuple]
) -> tuple[bool, ModelFactTuple | None]:
    """Whether the record supports summary tuple ``s``, and the record tuple it uniquely denotes."""
    if s.field == "clock":
        cands = {
            r
            for r in record
            if (r.attribute == "time" and r.value.endswith("t" + s.value))
            or (r.attribute == "clock" and r.value == s.value)
        }
        if len(cands) == 1:
            return True, next(iter(cands))
        return False, None
    if s.field == "date":
        ok = any(
            (r.attribute == "date" and r.value == s.value)
            or (r.attribute == "time" and r.value.startswith(s.value + "t"))
            for r in record
        )
        return ok, None
    cands_l = [
        r
        for r in record
        if r.attribute == s.attribute and _entity_matches(s.entity, r.entity)
    ]
    exact = [r for r in cands_l if r.entity == s.entity]
    if exact:
        pool = exact
    elif len({r.entity for r in cands_l}) == 1:
        pool = cands_l
    else:
        return False, None
    for r in pool:
        if r.value == s.value:
            return True, r
    return False, None


def _negated(text: str, start: int, negators: Sequence[str]) -> bool:
    words = re.findall(r"[\w']+", text[:start].lower())[-3:]
    return any(w in negators for w in words)


def _positive_hits(text: str, pattern: str, negators: Sequence[str]) -> list[str]:
    return [
        m.group(0).lower()
        for m in re.finditer(pattern, text, re.IGNORECASE)
        if not _negated(text, m.start(), negators)
    ]


def _subset_sums(values: Sequence[int]) -> set[int]:
    sums: set[int] = set()
    for size in range(2, len(values) + 1):
        for combo in itertools.combinations(values, size):
            sums.add(sum(combo))
    return sums


def _numbers(text: str) -> list[str]:
    for mask in _ID_MASKS:
        text = mask.sub(" ", text)
    return _NUMBER.findall(text)


def _word_pattern(word: str) -> str:
    return rf"\b{re.escape(word)}\w*"


class HandlerRecordSummaryFactCheck:
    """handle(request) -> result: the pure mechanical fact check."""

    def handle(
        self, request: ModelRecordSummaryFactCheckRequest
    ) -> ModelRecordSummaryFactCheckResult:
        rules = request.rules
        computed = rules_hash(rules)
        if request.rules_hash != computed or request.current_rules_hash != computed:
            return ModelRecordSummaryFactCheckResult(
                verdict="stale_rules",
                failed_facts=(),
                rules_hash=computed,
                checks_unevaluated=(),
            )
        failed: list[ModelFailedFact] = []
        unevaluated: list[str] = []
        by_check = {g.check: g for g in request.grounding}
        for name in rules.mandatory_checks:
            g = by_check.get(name)
            if g is None:
                unevaluated.append(name)
            elif not g.applicable:
                continue
            elif not g.evaluated:
                unevaluated.append(name)
            elif not g.passed:
                failed.append(
                    ModelFailedFact(
                        code="grounding_failed", detail=f"{name}: {g.reason}"
                    )
                )
        failed.extend(self._facts(request))
        verdict = "unevaluated" if unevaluated else ("refused" if failed else "pass")
        return ModelRecordSummaryFactCheckResult(
            verdict=verdict,
            failed_facts=tuple(failed),
            rules_hash=computed,
            checks_unevaluated=tuple(unevaluated),
        )

    def _facts(
        self, request: ModelRecordSummaryFactCheckRequest
    ) -> list[ModelFailedFact]:
        rules, record, summary = request.rules, request.record_text, request.summary
        rec = extract_facts(record, rules)
        sm = extract_facts(summary, rules)
        critical = rules.critical_fields
        failed: list[ModelFailedFact] = []
        covered: set[ModelFactTuple] = set()
        for s in sm:
            ok, target = _resolve(s, rec)
            if target is not None:
                covered.add(target)
            if not ok:
                failed.append(
                    ModelFailedFact(
                        code="unsupported_fact",
                        field=s.field,
                        entity=s.entity,
                        attribute=s.attribute,
                        value=s.value,
                        detail="no unique matching tuple in the record",
                    )
                )
        for r in rec:
            if r.field in critical and r not in covered:
                failed.append(
                    ModelFailedFact(
                        code="dropped_fact",
                        field=r.field,
                        entity=r.entity,
                        attribute=r.attribute,
                        value=r.value,
                    )
                )
        failed.extend(self._identifiers(record, summary))
        failed.extend(self._numbers(record, summary, rec, rules))
        failed.extend(self._vocabulary(record, summary, rules))
        return failed

    def _identifiers(self, record: str, summary: str) -> list[ModelFailedFact]:
        out: list[ModelFailedFact] = []
        rec_refs = {m.group(0).lower() for m in _REF.finditer(record)}
        rec_tickets = {m.group(0).lower() for m in _TICKET.finditer(record)}
        for m in _REF.finditer(summary):
            ref = m.group(0).lower()
            if not any(_entity_matches(ref, r) for r in rec_refs):
                out.append(ModelFailedFact(code="identifier_unsourced", value=ref))
        for m in _TICKET.finditer(summary):
            if m.group(0).lower() not in rec_tickets:
                out.append(
                    ModelFailedFact(
                        code="identifier_unsourced", value=m.group(0).lower()
                    )
                )
        return out

    def _numbers(
        self,
        record: str,
        summary: str,
        rec: Sequence[ModelFactTuple],
        rules: ModelExtractionRules,
    ) -> list[ModelFailedFact]:
        allowed = set(_NUMBER.findall(record))
        if rules.allow_derived_sums:
            counts = [
                int(r.value) for r in rec if r.field == "count" and r.value.isdigit()
            ]
            allowed |= {str(x) for x in _subset_sums(counts)}
        return [
            ModelFailedFact(code="number_unsourced", value=n)
            for n in _numbers(summary)
            if n not in allowed
        ]

    def _vocabulary(
        self, record: str, summary: str, rules: ModelExtractionRules
    ) -> list[ModelFailedFact]:
        out: list[ModelFailedFact] = []
        neg = rules.negators
        for word in rules.status_words:
            pat = rf"\b{re.escape(word)}\b"
            if _positive_hits(summary, pat, neg) and not _positive_hits(
                record, pat, neg
            ):
                out.append(ModelFailedFact(code="status_word_unsupported", value=word))
        for word in rules.slot_words:
            pat = rf"\b{re.escape(word)}s?\b"
            if _positive_hits(summary, pat, neg) and not _positive_hits(
                record, pat, neg
            ):
                out.append(ModelFailedFact(code="invented_slot", value=word))
        for term in rules.absence_terms:
            for m in re.finditer(
                rf"\bno\s+{re.escape(term)}\w*", summary, re.IGNORECASE
            ):
                if not re.search(_word_pattern(term), record, re.IGNORECASE):
                    out.append(
                        ModelFailedFact(
                            code="absence_claim_unsupported", value=m.group(0).lower()
                        )
                    )
        return out


# ---------------------------------------------------------------- extractor measurement
def miss_rate_upper_bound(n: int, misses: int) -> float:
    """One-sided 95 percent (Clopper-Pearson) upper bound on a miss rate after ``misses`` of ``n``."""
    if n <= 0:
        return 1.0
    if misses >= n:
        return 1.0

    def cdf(p: float) -> float:
        return sum(
            math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(misses + 1)
        )

    lo, hi = 0.0, 1.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if cdf(mid) > 0.05:
            lo = mid
        else:
            hi = mid
    return hi


def labeller_is_independent(
    labeller_id: str, model_family: str, rules: ModelExtractionRules
) -> bool:
    return labeller_id != rules.author_id and model_family != rules.author_model_family


def _row(
    kind: str,
    field: str,
    critical: bool,
    labels: set[tuple[str, ...]],
    found: set[tuple[str, ...]],
) -> ModelMetricRow:
    hits = len(labels & found)
    n = len(labels)
    return ModelMetricRow(
        kind=kind,
        field=field,
        critical=critical,
        instances=n,
        recall=hits / n if n else 1.0,
        precision=len(labels & found) / len(found) if found else 1.0,
        upper_bound=miss_rate_upper_bound(n, n - hits),
        unvalidated=critical and n < MIN_CRITICAL_INSTANCES,
    )


def measure_extraction(
    records: Sequence[Mapping[str, Any]], rules: ModelExtractionRules
) -> list[ModelMetricRow]:
    """Recall and precision per kind and field, plus an ALL-kinds aggregate row per field."""
    per: dict[tuple[str, str], tuple[set[tuple[str, ...]], set[tuple[str, ...]]]] = {}
    for rec in records:
        found = extract_facts(rec["text"], rules)
        for kind in (rec["kind"], "ALL"):
            for f in rules.fields:
                labels, ext = per.setdefault((kind, f.name), (set(), set()))
                labels |= {
                    (rec["id"], x["entity"], x["attribute"], x["value"])
                    for x in rec["labels"]
                    if x["field"] == f.name
                }
                ext |= {
                    (rec["id"], t.entity, t.attribute, t.value)
                    for t in found
                    if t.field == f.name
                }
    crit = rules.critical_fields
    return [
        _row(kind, field, field in crit, labels, ext)
        for (kind, field), (labels, ext) in sorted(per.items())
        if labels or ext
    ]


def bar_violations(
    rows: Sequence[ModelMetricRow], rules: ModelExtractionRules
) -> list[str]:
    out: list[str] = []
    for r in rows:
        where = f"{r.kind}/{r.field}"
        if r.critical and r.recall < 1.0:
            out.append(f"{where}: critical recall {r.recall:.3f} under 1.0")
        if not r.critical and r.recall < NON_CRITICAL_RECALL_BAR:
            out.append(
                f"{where}: recall {r.recall:.3f} under {NON_CRITICAL_RECALL_BAR}"
            )
        if r.critical and r.instances < MIN_CRITICAL_INSTANCES and not r.unvalidated:
            out.append(f"{where}: {r.instances} instances and not marked unvalidated")
    return out


def format_table(rows: Sequence[ModelMetricRow]) -> str:
    head = (
        f"{'kind':<22}{'field':<12}{'n':>5}{'recall':>8}{'prec':>8}{'ub95':>8}  status"
    )
    lines = [head]
    for r in rows:
        status = ("critical-" if r.critical else "") + (
            "unvalidated" if r.unvalidated else "validated"
        )
        lines.append(
            f"{r.kind:<22}{r.field:<12}{r.instances:>5}{r.recall:>8.3f}{r.precision:>8.3f}"
            f"{r.upper_bound:>8.3f}  {status}"
        )
    return "\n".join(lines)


__all__ = [
    "HandlerRecordSummaryFactCheck",
    "bar_violations",
    "extract_facts",
    "format_table",
    "labeller_is_independent",
    "measure_extraction",
    "miss_rate_upper_bound",
]
