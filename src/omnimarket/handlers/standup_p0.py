# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The people-decided P0 list every daily report leads with (OMN-27788).

RULING 2026-12-17T15:49:29Z (standup): "stop letting the AI daily report agent dictate blockers; humans should decide what's
truly P0". The list is one declared setting, ``p0_items`` and ``fast_follow`` of the ``standup_milestone`` overlay: read from the
settings store first, the overlay file only bootstraps a host while the store holds no record. This module reads it, gives each
P0 item its live state from the milestone's own checks, renders it, and holds the one rule every report's checker applies: a
draft that calls anything a blocker which is not on the P0 list is refused. An agent-found red that is not on the list goes in
a short "seen, not blocking" line or is dropped.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_standup_milestone_overlay import (
    ModelStandupMilestoneOverlay,
)

OVERLAY_ID = "standup_milestone"
Item = dict[str, Any]

NOT_BLOCKING_RE = re.compile(r"\bnot\s+(?:a\s+)?block(?:ing|er|ers)\b", re.IGNORECASE)
NOTHING_RE = re.compile(r"^\W*(?:nothing|none|no\s+(?:one|blockers?))\b", re.IGNORECASE)
BLOCK_WORD_RE = re.compile(r"\bblock(?:ed|er|ers|ing)\b", re.IGNORECASE)
SEEN_MAX_WORDS = 30
# What a sentence about a P0 item must say for each live state the facts read.
STATE_SAYS = {
    "works": re.compile(
        r"\bworks\b|\bworking\b|\bis up\b|rolled out|\bpassed\b", re.IGNORECASE
    ),
    "fails": re.compile(
        r"does not work|not working|\bfail|\bbroken\b|\brefused\b|\bnot yet\b",
        re.IGNORECASE,
    ),
    "not_built": re.compile(
        r"not built|not yet|no check|unproven|not (?:yet )?proven|not tested|not checked",
        re.IGNORECASE,
    ),
    "error": re.compile(r"cannot be read|could not be read|unread", re.IGNORECASE),
}


def unconfigured(problem: str) -> Item:
    """The reading of a P0 list that could not be read or is not declared: loud, never an empty list that passes."""
    return {
        "configured": False,
        "problem": problem,
        "source": "",
        "items": [],
        "fast_follow": [],
    }


def p0_of_document(document: ModelStandupMilestoneOverlay) -> Item:
    """The P0 list of a validated overlay document, or the loud reading of a document that declares none."""
    if not document.p0_items:
        return unconfigured(
            f"the {OVERLAY_ID} overlay declares no p0_items; people have not decided what is P0, so no report can name a blocker"
        )
    return {
        "configured": True,
        "problem": "",
        "source": "",
        "items": [i.model_dump(mode="json") for i in document.p0_items],
        "checks": [c.model_dump(mode="json") for c in document.p0_checks],
        "fast_follow": [i.model_dump(mode="json") for i in document.fast_follow],
    }


def invalid_problem(error: ValidationError) -> str:
    """The plain sentence for a P0 list that does not validate: the fields, never the values."""
    fields = sorted(
        {
            ".".join(str(part) for part in e["loc"]) or "<document>"
            for e in error.errors(include_input=False, include_context=False)
        }
    )
    return f"the {OVERLAY_ID} overlay's P0 list is invalid: fields {fields}"


def _check_state(states: Sequence[str]) -> str:
    if not states:
        return "not_built"
    found = set(states)
    if "fails" in found:
        return "fails"
    if "error" in found:
        return "error"
    return "not_built" if "not_built" in found else "works"


def with_states(
    p0: Item,
    steps: Sequence[Mapping[str, Any]],
    p0_checks: Sequence[Mapping[str, Any]] = (),
) -> Item:
    """Give each P0 item its live state: the worst reading among the checks it names, else not_built with its reason.

    A name resolves to a milestone step's check or to a read ``p0_checks`` entry (OMN-28115); the readings are the handler's.
    """
    if not p0.get("configured"):
        return p0
    readings: dict[str, Item] = {
        str(c["id"]): dict(c) for s in steps for c in s.get("checks") or []
    }
    readings |= {str(c["id"]): dict(c) for c in p0_checks}
    items: list[Item] = []
    for raw in p0["items"]:
        item = dict(raw)
        known = [readings[c] for c in item["check_ids"] if c in readings]
        missing = [c for c in item["check_ids"] if c not in readings]
        if missing:
            item["state"] = "error"
            item["reason"] = (
                f"names checks the milestone does not declare: {', '.join(missing)}"
            )
        elif not known:
            item["state"] = "not_built"
            item["reason"] = item["not_built"]
        else:
            item["state"] = _check_state([str(r["state"]) for r in known])
            bad = [r for r in known if r["state"] != "works"]
            item["reason"] = (
                "; ".join(f"{r['covers']}: {r['reason']}" for r in bad)
                if bad
                else "; ".join(str(r["covers"]) for r in known)
            )
        items.append(item)
    return {**p0, "items": items}


def render_p0_lines(p0: Item) -> list[str]:
    """The lines that open every report's facts: the P0 list the people decided, each item with its live state."""
    if not p0.get("configured"):
        return [
            f"P0 list: SETTING MISSING, {p0.get('problem', '')}",
            "  the report cannot lead with the P0 list; the checker fails every draft until the setting is declared",
        ]
    lines = [f"P0 (decided by people; read from {p0['source']}):"]
    for item in p0["items"]:
        when = f" ({item['when']})" if item.get("when") else ""
        lines.append(
            f"  {item['id']} {item['name']}{when}: {str(item.get('state', 'unread')).upper()}"
        )
        if item.get("reason"):
            lines.append(f"    {item['reason']}")
    for follow in p0["fast_follow"]:
        lines.append(f"  fast follow, not a blocker: {follow['name']}")
    return lines


def names(text: str, entry: Mapping[str, Any]) -> bool:
    """True when ``text`` holds one of the entry's keywords (whole phrase, any case)."""
    low = text.casefold()
    return any(str(k).casefold() in low for k in entry.get("keywords") or ())


def sentences(text: str) -> list[str]:
    """The sentences of a paragraph, each stripped; blank ones dropped."""
    return [
        s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip(" \t*_-•")
    ]


def item_findings(text: str, p0: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(rule, message) for each P0 item ``text`` leaves out, and each one it states in words the live state contradicts."""
    out: list[tuple[str, str]] = []
    for item in p0["items"]:
        said = next((s for s in sentences(text) if names(s, item)), None)
        if said is None:
            out.append(
                (
                    "p0-item",
                    f"the P0 section does not name {item['name']!r}; say it with one of: {', '.join(item['keywords'])}",
                )
            )
            continue
        state = str(item.get("state"))
        wants = STATE_SAYS.get(state)
        contradicts = state == "works" and bool(
            STATE_SAYS["fails"].search(said) or STATE_SAYS["not_built"].search(said)
        )
        if wants is not None and (wants.search(said) is None or contradicts):
            out.append(
                (
                    "p0-state",
                    f"the facts read {item['name']!r} as {state}; its sentence in the P0 section must say so in plain words",
                )
            )
    return out


def blocker_findings(
    text: str,
    p0: Mapping[str, Any],
    *,
    every_sentence: bool,
    seen_max_words: int = SEEN_MAX_WORDS,
) -> list[tuple[str, str]]:
    """(rule, message) for each blocker a draft names that the people did not put on the P0 list.

    ``every_sentence`` is the Still blocked paragraph, where each sentence names a blocker; elsewhere only a sentence that uses
    a blocking word does. A sentence that says it is not blocking is the "seen, not blocking" line: allowed, short, and the only
    place an agent-found red or a fast follow may appear.
    """
    out: list[tuple[str, str]] = []
    seen_words = 0
    for sentence in sentences(text):
        if not (every_sentence or BLOCK_WORD_RE.search(sentence)):
            continue
        if NOT_BLOCKING_RE.search(sentence):
            seen_words += len(sentence.split())
            continue
        if NOTHING_RE.match(sentence):
            continue
        on_list = [i for i in p0["items"] if names(sentence, i)]
        follows = [i for i in p0["fast_follow"] if names(sentence, i)]
        if on_list:
            continue
        if follows:
            out.append(
                (
                    "blocker-fast-follow",
                    f"{follows[0]['name']!r} is a fast follow the people ruled is not a blocker; say it only in a 'Seen, not blocking:' line or drop it",
                )
            )
        else:
            out.append(
                (
                    "blocker-not-p0",
                    f"{sentence[:80]!r} names a blocker that is not on the P0 list the people decided; put it in a 'Seen, not blocking:' line or drop it",
                )
            )
    if seen_words > seen_max_words:
        out.append(
            (
                "seen-not-blocking-long",
                f"the 'not blocking' sentences run {seen_words} words, limit {seen_max_words}; keep that line short or drop it",
            )
        )
    return out


__all__ = [
    "BLOCK_WORD_RE",
    "OVERLAY_ID",
    "SEEN_MAX_WORDS",
    "STATE_SAYS",
    "blocker_findings",
    "invalid_problem",
    "item_findings",
    "names",
    "p0_of_document",
    "render_p0_lines",
    "sentences",
    "unconfigured",
    "with_states",
]
