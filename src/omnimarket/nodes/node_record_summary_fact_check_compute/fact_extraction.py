# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed fact extraction: entity, attribute, value and polarity tuples read from record or summary text.

Pure: the rules arrive as a typed value, nothing is read from disk, and the output order follows the text.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    ModelExtractionRules,
    ModelFact,
)

_DATETIME = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::\d{2})?Z?")
_DATE = re.compile(r"(?<![\d-])(\d{4}-\d{2}-\d{2})(?![\d-])")
_CLOCK = re.compile(r"(?<![\d:-])(\d{2}:\d{2})(?![\d:])")
_PR_REF = re.compile(r"(?:(?P<repo>[A-Za-z][\w.\-]*))?#(?P<n>\d+)")
_TICKET = re.compile(r"\bOMN-\d+\b")
_TOKEN = re.compile(r"[#\w][\w#./\-]*")
_NEGATORS = ("not", "no", "never", "without", "isn't", "aren't", "n't")


def _words(text: str) -> list[str]:
    return [w.rstrip(".-/").lower() for w in _TOKEN.findall(text)]


def _mask(text: str, pattern: re.Pattern[str]) -> str:
    return pattern.sub(lambda m: " " * len(m.group(0)), text)


def record_repo_map(text: str) -> dict[str, frozenset[str]]:
    """Map a PR number to the repositories that hold it in this text."""
    repos: dict[str, set[str]] = {}
    for m in _PR_REF.finditer(text):
        if m.group("repo"):
            repos.setdefault(m.group("n"), set()).add(m.group("repo").lower())
    return {n: frozenset(r) for n, r in repos.items()}


def record_dates_by_clock(text: str) -> dict[str, frozenset[str]]:
    """Map an HH:MM to the dates the text holds for that time."""
    dates: dict[str, set[str]] = {}
    for m in _DATETIME.finditer(text):
        dates.setdefault(m.group(2), set()).add(m.group(1))
    return {c: frozenset(d) for c, d in dates.items()}


def _entity(repo: str | None, n: str, repo_map: dict[str, frozenset[str]]) -> str:
    if repo:
        return f"{repo.lower()}#{n}"
    repos = repo_map.get(n, frozenset())
    if len(repos) == 1:
        return f"{next(iter(repos))}#{n}"
    return f"#{n}"


def _pr_facts(
    text: str, rules: ModelExtractionRules, repo_map: dict[str, frozenset[str]]
) -> list[ModelFact]:
    facts: list[ModelFact] = []
    refs = list(_PR_REF.finditer(text))
    states = set(rules.pr_states)
    for i, m in enumerate(refs):
        end = refs[i + 1].start() if i + 1 < len(refs) else len(text)
        after = _words(text[m.end() : end])[: rules.max_cue_tokens]
        value = next((w for w in after if w in states), None)
        if value is None:
            start = refs[i - 1].end() if i else 0
            before = _words(text[start : m.start()])[-2:]
            value = next((w for w in reversed(before) if w in states), None)
        if value is not None:
            facts.append(
                ModelFact(
                    field="pr_state",
                    entity=_entity(m.group("repo"), m.group("n"), repo_map),
                    attribute="state",
                    value=value,
                )
            )
    return facts


def _count_facts(text: str, rules: ModelExtractionRules) -> list[ModelFact]:
    masked = _mask(_mask(_mask(text, _DATETIME), _DATE), _CLOCK)
    lowered = masked.lower()
    facts: list[ModelFact] = []
    for z in rules.zero_phrases:
        if z.phrase in lowered:
            facts.append(
                ModelFact(field="count", entity="record", attribute=z.label, value="0")
            )
    labels = set(rules.count_labels)
    toks = [t.rstrip(".-/").lower() for t in _TOKEN.findall(masked)]
    i = 0
    while i < len(toks) - 1:
        a, b = toks[i], toks[i + 1]
        if a in labels and b.isdigit():
            facts.append(
                ModelFact(field="count", entity="record", attribute=a, value=b)
            )
            i += 2
        elif a.isdigit() and b in labels:
            facts.append(
                ModelFact(field="count", entity="record", attribute=b, value=a)
            )
            i += 2
        else:
            i += 1
    return facts


def _datetime_facts(
    text: str, rules: ModelExtractionRules, clock_map: dict[str, frozenset[str]]
) -> list[ModelFact]:
    facts: list[ModelFact] = []
    cues = set(rules.time_cues)
    for m in _DATETIME.finditer(text):
        before = _words(text[: m.start()])[-4:]
        cue = next((w for w in reversed(before) if w in cues), "time")
        facts.append(
            ModelFact(
                field="datetime",
                entity="record",
                attribute=cue,
                value=f"{m.group(1)}T{m.group(2)}",
            )
        )
    masked = _mask(text, _DATETIME)
    for m in _CLOCK.finditer(masked):
        before = _words(masked[: m.start()])[-4:]
        cue = next((w for w in reversed(before) if w in cues), "time")
        dates = clock_map.get(m.group(1), frozenset())
        value = (
            f"{next(iter(dates))}T{m.group(1)}"
            if len(dates) == 1
            else f"ambiguous:{m.group(1)}"
        )
        facts.append(
            ModelFact(field="datetime", entity="record", attribute=cue, value=value)
        )
    return facts


def _date_facts(text: str) -> list[ModelFact]:
    masked = _mask(text, _DATETIME)
    return [
        ModelFact(field="date", entity="record", attribute="date", value=m.group(1))
        for m in _DATE.finditer(masked)
    ]


def _ticket_facts(text: str, rules: ModelExtractionRules) -> list[ModelFact]:
    facts: list[ModelFact] = []
    lowered = text.lower()
    tickets = list(_TICKET.finditer(text))
    for i, m in enumerate(tickets):
        window_start = tickets[i - 1].end() if i else 0
        window = lowered[max(window_start, m.start() - 40) : m.start()]
        cue = next((c for c in rules.blocker_cues if window.rstrip().endswith(c)), None)
        if cue is None:
            facts.append(
                ModelFact(
                    field="ticket",
                    entity="record",
                    attribute="mentioned",
                    value=m.group(0),
                )
            )
            continue
        head = window.rstrip()[: -len(cue)].split()[-3:]
        negated = any(w in _NEGATORS for w in head)
        entity = tickets[i - 1].group(0) if i else "record"
        facts.append(
            ModelFact(
                field="blocker",
                entity=entity,
                attribute="blocker",
                value=m.group(0),
                polarity=not negated,
            )
        )
        facts.append(
            ModelFact(
                field="ticket", entity="record", attribute="mentioned", value=m.group(0)
            )
        )
    return facts


def extract_facts(
    text: str,
    rules: ModelExtractionRules,
    *,
    repo_map: dict[str, frozenset[str]],
    clock_map: dict[str, frozenset[str]],
) -> tuple[ModelFact, ...]:
    """Extract every typed fact the rules know from one text."""
    facts = (
        _pr_facts(text, rules, repo_map)
        + _count_facts(text, rules)
        + _datetime_facts(text, rules, clock_map)
        + _date_facts(text)
        + _ticket_facts(text, rules)
    )
    return tuple(facts)


def is_negated_at(text: str, start: int) -> bool:
    """True when a negator sits in the three words before position start."""
    return any(w in _NEGATORS for w in _words(text[:start])[-3:])
