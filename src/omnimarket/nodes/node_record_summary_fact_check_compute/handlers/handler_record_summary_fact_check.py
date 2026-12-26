# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check a record summary against its record (pure: no I/O, no clock, no settings).

Facts are entity, attribute, value and polarity tuples. Every critical record fact must appear in the summary,
and no summary fact may contradict or lack a record fact. A status word, an invented slot label or noun, and
an absence claim must each be supported by the record. An unevaluated mandatory grounding check is a refusal.
"""

from __future__ import annotations

import re
from itertools import combinations

from omnimarket.nodes.node_record_summary_fact_check_compute.fact_extraction import (
    extract_facts,
    is_negated_at,
    record_dates_by_clock,
    record_repo_map,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    EnumFactCheckVerdict,
    ModelExtractionRules,
    ModelFact,
    ModelFailedFact,
    ModelRecordSummaryFactCheckRequest,
    ModelRecordSummaryFactCheckResult,
    rules_hash,
)

_ABSENCE = re.compile(
    r"\bno\s+(?P<noun>[a-z]+(?:/[a-z]+)*)\b[^.\n]{0,40}?\b(?:has|have|had)\s+"
    r"(?:happened|occurred|run|taken\s+place)",
    re.IGNORECASE,
)


def _key(f: ModelFact) -> tuple[str, str, str, str, bool]:
    return (f.field, f.entity, f.attribute, f.value, f.polarity)


def _group(f: ModelFact) -> tuple[str, str, str]:
    return (f.field, f.entity, f.attribute)


def _present(
    record_fact: ModelFact, summary_keys: set[tuple[str, str, str, str, bool]]
) -> bool:
    if _key(record_fact) in summary_keys:
        return True
    if record_fact.field == "datetime":
        return (
            record_fact.field,
            record_fact.entity,
            "time",
            record_fact.value,
            record_fact.polarity,
        ) in summary_keys
    return False


def _supported(
    sf: ModelFact,
    record_keys: set[tuple[str, str, str, str, bool]],
    record_values: dict[str, set[str]],
    rules: ModelExtractionRules,
    count_values: list[int],
) -> bool:
    if _key(sf) in record_keys:
        return True
    if sf.field == "datetime" and sf.attribute == "time":
        return sf.value in record_values.get("datetime", set())
    if sf.field == "date":
        return sf.value in record_values.get("date_all", set())
    if sf.field == "ticket":
        return sf.value in record_values.get("ticket", set())
    if sf.field == "count" and rules.allow_derived_sums and sf.value.isdigit():
        target = int(sf.value)
        return any(
            sum(c) == target
            for n in range(2, min(len(count_values), 4) + 1)
            for c in combinations(count_values, n)
        )
    return False


def _status_failures(
    record: str, summary: str, rules: ModelExtractionRules
) -> list[ModelFailedFact]:
    failures: list[ModelFailedFact] = []
    for word in rules.status_words:
        pattern = re.compile(rf"(?<![\w-]){re.escape(word)}(?![\w-])", re.IGNORECASE)
        in_record_plain = any(
            not is_negated_at(record, m.start()) for m in pattern.finditer(record)
        )
        stem = word[:6].lower()
        for m in pattern.finditer(summary):
            if is_negated_at(summary, m.start()):
                supported = stem in record.lower()
            else:
                supported = in_record_plain
            if not supported:
                failures.append(
                    ModelFailedFact(reason="unsupported_status_word", detail=word)
                )
                break
    return failures


def _slot_failures(
    record: str, summary: str, rules: ModelExtractionRules
) -> list[ModelFailedFact]:
    failures: list[ModelFailedFact] = []
    lowered_record = record.lower()
    for label in rules.slot_labels:
        line = re.compile(
            rf"^\s*(?:[-*]\s*)?{re.escape(label)}\s*:", re.IGNORECASE | re.MULTILINE
        )
        cell = re.compile(rf"(?<![\w-]){re.escape(label)}\s*[:|=]", re.IGNORECASE)
        if line.search(summary) and not cell.search(record):
            failures.append(ModelFailedFact(reason="invented_slot", detail=label))
    lowered_summary = summary.lower()
    for noun in rules.slot_nouns:
        stem = noun[:5]
        if (
            re.search(rf"\b{re.escape(noun)}\b", lowered_summary)
            and stem not in lowered_record
        ):
            failures.append(ModelFailedFact(reason="invented_slot_prose", detail=noun))
    return failures


def _absence_failures(record: str, summary: str) -> list[ModelFailedFact]:
    failures: list[ModelFailedFact] = []
    lowered = record.lower()
    for m in _ABSENCE.finditer(summary):
        parts = m.group("noun").lower().split("/")
        if not any(p[:5] in lowered for p in parts):
            failures.append(
                ModelFailedFact(
                    reason="unsupported_absence_claim", detail=m.group("noun")
                )
            )
    return failures


class HandlerRecordSummaryFactCheck:
    """Typed fact check of one summary against its record."""

    def handle(
        self, request: ModelRecordSummaryFactCheckRequest
    ) -> ModelRecordSummaryFactCheckResult:
        rules = request.rules
        current_hash = rules_hash(rules)
        if request.rules_hash != current_hash:
            return ModelRecordSummaryFactCheckResult(
                verdict=EnumFactCheckVerdict.STALE_RULES,
                failed_facts=(),
                checks_unevaluated=(),
                rules_hash=current_hash,
                blind_spots=rules.known_blind_spots,
            )

        failed: list[ModelFailedFact] = []
        unevaluated: list[str] = []
        by_name = {g.check_name: g for g in request.grounding}
        for name in rules.mandatory_checks:
            g = by_name.get(name)
            if g is None or (g.applicable and not g.evaluated):
                unevaluated.append(name)
            elif g.applicable and g.passed is not True:
                failed.append(ModelFailedFact(reason="grounding_failed", detail=name))

        repo_map = record_repo_map(request.record_text)
        clock_map = record_dates_by_clock(request.record_text)
        rf = extract_facts(
            request.record_text, rules, repo_map=repo_map, clock_map=clock_map
        )
        sf = extract_facts(
            request.summary, rules, repo_map=repo_map, clock_map=clock_map
        )
        record_keys = {_key(f) for f in rf}
        summary_keys = {_key(f) for f in sf}
        record_groups = {_group(f) for f in rf}
        record_values: dict[str, set[str]] = {}
        for f in rf:
            record_values.setdefault(f.field, set()).add(f.value)
        record_values["date_all"] = {f.value for f in rf if f.field == "date"} | {
            f.value.split("T")[0] for f in rf if f.field == "datetime"
        }
        count_values = [int(f.value) for f in rf if f.field == "count"]

        critical = set(rules.critical_fields)
        for f in rf:
            if f.field in critical and f.polarity and not _present(f, summary_keys):
                failed.append(ModelFailedFact(reason="missing_or_changed_fact", fact=f))
        for f in sf:
            if _supported(f, record_keys, record_values, rules, count_values):
                continue
            reason = (
                "conflicting_fact" if _group(f) in record_groups else "unsupported_fact"
            )
            failed.append(ModelFailedFact(reason=reason, fact=f))

        failed.extend(_status_failures(request.record_text, request.summary, rules))
        failed.extend(_slot_failures(request.record_text, request.summary, rules))
        failed.extend(_absence_failures(request.record_text, request.summary))

        if failed:
            verdict = EnumFactCheckVerdict.REFUSE
        elif unevaluated:
            verdict = EnumFactCheckVerdict.UNEVALUATED
        else:
            verdict = EnumFactCheckVerdict.PASS
        return ModelRecordSummaryFactCheckResult(
            verdict=verdict,
            failed_facts=tuple(failed),
            checks_unevaluated=tuple(unevaluated),
            rules_hash=current_hash,
            blind_spots=rules.known_blind_spots,
        )
