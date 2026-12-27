# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refusals carried from the retired closer into the closeout decision (OMN-28270).

Pure: every fact arrives in ``ModelCloserGuardFacts`` and a fact that was not read holds.
The rules are those of ``node_evidence_autoclose_sweep_effect`` (omnibase_infra): the
exclusion fence, open children, cited pull requests with declared supersession, and the
hold on a ticket whose closer-written Done was reopened.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, NamedTuple

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.models.closer_guard_facts import (
    ModelCloserChild,
    ModelCloserGuardFacts,
    ModelCloserPrState,
    ModelCloserStateChange,
    ModelCloserVerdictCounts,
)
from omnimarket.models.model_ticket_io import ModelCreateTicketResult

MAX_CITED_PRS = int(
    packaged_contract_value(
        "omnimarket.nodes.node_dod_closeout_sweep_compute",
        "closer_bounds",
        "max_cited_prs",
    )
)
_FINISHED = frozenset({"completed", "canceled"})
# An evidence companion is a receipt, not the shipped work.
_WEAK_REPOS = frozenset({"onex_change_control"})
_URL_REF = re.compile(
    r"https?://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)", re.IGNORECASE
)
_HASH_REF = re.compile(r"\b(OmniNode-ai/[\w.-]+)#(\d+)\b", re.IGNORECASE)
_BARE_REF = re.compile(r"\b(?:pr|pull(?:\s+request)?)\b[:\s-]*#(\d+)\b", re.IGNORECASE)
_SUPERSEDED = re.compile(r"\bsuperseded\s+by\b", re.IGNORECASE)


class Hold(NamedTuple):
    code: str
    reason: str
    unread: bool = False


def _repo_key(repo: str) -> str:
    return repo.rsplit("/", 1)[-1].lower()


def _qualified(text: str) -> list[tuple[str, int]]:
    found = [(f"{m[1]}/{m[2]}", int(m[3])) for m in _URL_REF.finditer(text)]
    found += [(m[1], int(m[2])) for m in _HASH_REF.finditer(text)]
    return found


def cited_refs(
    description: str, attachment_urls: tuple[str, ...]
) -> list[tuple[str | None, int]]:
    """Every product PR the ticket cites, once; a bare ``PR #n`` has no repository."""
    refs: dict[tuple[str, int], tuple[str | None, int]] = {}
    for text in (description, *attachment_urls):
        for repo, number in _qualified(text):
            if _repo_key(repo) not in _WEAK_REPOS:
                refs.setdefault((_repo_key(repo), number), (repo, number))
    numbers = {number for _, number in refs}
    for match in _BARE_REF.finditer(description):
        if int(match[1]) not in numbers:
            refs.setdefault(("", int(match[1])), (None, int(match[1])))
    return list(refs.values())


def declared_successors(description: str) -> dict[tuple[str, int], tuple[str, int]]:
    """``X superseded by Y``, one declaration per line, keyed by the closed X."""
    out: dict[tuple[str, int], tuple[str, int]] = {}
    for line in description.splitlines():
        phrase = _SUPERSEDED.search(line)
        if phrase is None:
            continue
        successor = _qualified(line[phrase.end() :])
        if not successor:
            continue
        for repo, number in _qualified(line[: phrase.start()]):
            out[(_repo_key(repo), number)] = successor[0]
    return out


def excluded_hold(facts: ModelCloserGuardFacts | None, ticket_id: str) -> Hold | None:
    """The standing fence, read before any evidence is judged."""
    if facts is None or facts.excluded_ticket_ids is None:
        return Hold("exclusion:unread", "the exclusion list was not read", True)
    fenced = {i.strip().upper() for i in facts.excluded_ticket_ids}
    if ticket_id.strip().upper() in fenced:
        return Hold("exclusion:listed", f"{ticket_id} is on the exclusion list")
    return None


def _children_hold(facts: ModelCloserGuardFacts) -> Hold | None:
    if facts.children is None or any(not c.state_type for c in facts.children):
        return Hold("children:unread", "the ticket's children were not read", True)
    still_open = [c.ticket_id for c in facts.children if c.state_type not in _FINISHED]
    if still_open:
        return Hold("children:open", f"open child tickets: {', '.join(still_open)}")
    return None


def _cited_hold(facts: ModelCloserGuardFacts) -> Hold | None:
    if facts.description is None or facts.attachment_urls is None:
        return Hold("cited-prs:unread", "the ticket's citations were not read", True)
    refs = cited_refs(facts.description, facts.attachment_urls)
    if len(refs) > MAX_CITED_PRS:
        return Hold(
            "cited-prs:over-limit",
            f"the ticket cites {len(refs)} pull requests, over {MAX_CITED_PRS}",
        )
    states: dict[tuple[str, int], ModelCloserPrState] = {
        (_repo_key(p.repo), p.number): p for p in facts.pull_requests or ()
    }
    successors = declared_successors(facts.description)
    for repo, number in refs:
        if repo is None:
            return Hold(
                "cited-prs:unresolvable",
                f"cited pull request #{number} names no repository",
            )
        name = f"{repo}#{number}"
        read = states.get((_repo_key(repo), number))
        if read is None:
            return Hold("cited-prs:unread", f"{name} was not read", True)
        if read.state == "open":
            return Hold("cited-prs:open", f"{name} is open")
        if read.state == "closed":
            successor = successors.get((_repo_key(repo), number))
            if successor is None:
                return Hold(
                    "cited-prs:closed-unmerged",
                    f"{name} closed without a merge and names no successor",
                )
            then = f"{successor[0]}#{successor[1]}"
            next_read = states.get((_repo_key(successor[0]), successor[1]))
            if next_read is None:
                return Hold("cited-prs:unread", f"successor {then} was not read", True)
            if next_read.state != "merged":
                return Hold(
                    f"cited-prs:{_successor_code(next_read)}",
                    f"successor {then} is not merged",
                )
    return None


def _successor_code(read: ModelCloserPrState) -> str:
    return "open" if read.state == "open" else "closed-unmerged"


def _reopened_at(
    history: tuple[ModelCloserStateChange, ...], closer: str
) -> tuple[datetime | None, bool]:
    """When a Done the closer wrote was last taken back, and whether an author was unknown."""
    done: ModelCloserStateChange | None = None
    reopened: datetime | None = None
    unknown = False
    for change in sorted(history, key=lambda c: c.at):
        if change.to_type == "completed" and change.from_type != "completed":
            done = change
        elif change.from_type == "completed" and change.to_type != "completed":
            if done is None:
                continue
            if not done.actor_id or done.actor_id == closer:
                reopened = change.at
            elif not closer:
                unknown = True
    return reopened, unknown


def verdict_fingerprint(counts: ModelCloserVerdictCounts) -> str:
    """The same counters are the same verdict."""
    return (
        f"total={counts.total_checks};verified={counts.verified_count};"
        f"failed={counts.failed_count};non_probative={counts.non_probative_count};"
        f"behavior={counts.behavior_proving_count}"
    )


def _moment(text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _proof_landed_after(facts: ModelCloserGuardFacts, reverted: datetime) -> bool:
    """Every cited merge time readable and at least one at or after the revert."""
    if facts.description is None or facts.attachment_urls is None:
        return False
    cited = {
        (_repo_key(repo), number)
        for repo, number in cited_refs(facts.description, facts.attachment_urls)
        if repo is not None
    }
    moments = [
        _moment(p.merged_at)
        for p in facts.pull_requests or ()
        if p.state == "merged" and (_repo_key(p.repo), p.number) in cited
    ]
    return (
        bool(moments)
        and all(m is not None for m in moments)
        and any(m is not None and m >= reverted for m in moments)
    )


def _reopened_hold(
    facts: ModelCloserGuardFacts,
    verdict: ModelCloserVerdictCounts | None,
    bound_verified: bool,
) -> Hold | None:
    if facts.state_history is None:
        return Hold("history:unread", "the ticket's state history was not read", True)
    reverted, unknown = _reopened_at(facts.state_history, facts.closer_actor_id)
    if unknown:
        return Hold(
            "history:closer-unread",
            "a Done was reopened and the closer's own actor was not read",
            True,
        )
    if reverted is None:
        return None
    before = facts.reopened_verdict
    if before is None or verdict is None:
        if bound_verified and _proof_landed_after(facts, reverted):
            return None
        return Hold(
            "reopened:verdict-unread",
            "the closer's Done was reopened and the verdict it rested on was not read",
            True,
        )
    if verdict_fingerprint(before) == verdict_fingerprint(verdict):
        return Hold(
            "reopened:unchanged",
            "the closer's Done was reopened and the verdict has not changed",
        )
    return None


def carried_holds(
    facts: ModelCloserGuardFacts,
    verdict: ModelCloserVerdictCounts | None,
    bound_verified: bool,
) -> list[Hold]:
    """Every carried refusal that applies, the exclusion fence aside."""
    holds = (
        _children_hold(facts),
        _cited_hold(facts),
        _reopened_hold(facts, verdict, bound_verified),
    )
    return [h for h in holds if h is not None]


def counts_of(reading: Mapping[str, Any]) -> ModelCloserVerdictCounts | None:
    """The counters a verifier reading carries, or None when any is missing."""
    names = ModelCloserVerdictCounts.model_fields
    values = {name: reading.get(name) for name in names}
    if any(type(v) is not int for v in values.values()):
        return None
    return ModelCloserVerdictCounts.model_validate(values)


def guard_facts_from_read(
    read: ModelCreateTicketResult,
    *,
    excluded_ticket_ids: tuple[str, ...] | None,
    pull_requests: tuple[ModelCloserPrState, ...] | None,
    reopened_verdict: ModelCloserVerdictCounts | None = None,
) -> ModelCloserGuardFacts:
    """The facts of one ticket write node read, plus what the caller read elsewhere.

    A part the read marks unread stays None, so the rules hold on it.
    """
    ok = read.status == "read"
    history = read.state_history if ok and read.state_history_read else None
    return ModelCloserGuardFacts(
        excluded_ticket_ids=excluded_ticket_ids,
        children=None
        if not ok or read.children is None
        else tuple(
            ModelCloserChild(ticket_id=c.ticket_id, state_type=c.state_type)
            for c in read.children
        ),
        description=read.description_body if ok else None,
        attachment_urls=None
        if not ok or read.attachment_urls is None
        else tuple(read.attachment_urls),
        pull_requests=pull_requests,
        state_history=None
        if history is None
        else tuple(
            ModelCloserStateChange(
                at=t.at,
                from_type=t.from_type,
                to_type=t.to_type,
                actor_id=t.actor_id,
            )
            for t in history
        ),
        closer_actor_id=read.writer_id,
        reopened_verdict=reopened_verdict,
    )
