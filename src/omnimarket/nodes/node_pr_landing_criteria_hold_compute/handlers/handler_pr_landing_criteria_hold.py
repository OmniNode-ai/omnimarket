# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPrLandingCriteriaHold: the landing criteria hold, a pure function (OMN-27677).

``handle(request: ModelCriteriaHoldInput) -> ModelCriteriaHoldResult``. The criteria check node
(``node_dod_criteria_check_effect``, which reads the ticket through the project tracker) answers
``merge_blocked``; this decides what that hold means for a merge about to be made:

* drift on criteria the change does not deliver (its contract's ``delivers`` list) is set aside with one
  ``criteria_drift_undelivered`` row;
* drift the merge base already carries (the head's contract keeps the base's and adds nothing naming the
  drifted labels or items) is lifted with one ``criteria_drift_inherited`` row;
* every other hold stands exactly as the check gave it, and so does anything unread.

No clock, no I/O: the contracts, the merge base and the check result are inputs.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from omnimarket.models.pr_landing_criteria_hold.model_criteria_hold import (
    ModelCriteriaDriftEntry,
    ModelCriteriaHoldInput,
    ModelCriteriaHoldResult,
    ModelCriteriaHoldRow,
)

CRITERIA_INHERITED_KIND = "criteria_drift_inherited"
CRITERIA_UNDELIVERED_KIND = "criteria_drift_undelivered"
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_TICKET_ID_RE = re.compile(r"[A-Z][A-Z0-9]*-\d+")
_AC_LABEL = re.compile(
    r"^[\s>*_+-]*(?:\*\*)?\s*(AC|DOD)[-_ .]?(\d+)([a-zA-Z]?)\b", re.IGNORECASE
)
_OWN_DRIFT_KINDS = frozenset({"edited", "retired_live", "restated"})
_NOT_DRIFT_PREFIXES = ("CRITERIA_UNREADABLE", "criteria check not run")
# A check body of a dod_evidence entry is never read by the drift rule, so it is compared as absent.
_INERT_KEYS: dict[str, frozenset[str]] = {"dod_evidence": frozenset({"checks"})}
_DETAIL_MAX = 400


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _canonical_label(text: object) -> str:
    match = _AC_LABEL.match(str(text or "").strip())
    return (
        f"{match.group(1).upper()}{int(match.group(2))}{match.group(3)}"
        if match
        else ""
    )


def _delivers_of(doc: Mapping[str, Any]) -> frozenset[str]:
    raw = doc.get("delivers")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(label for label in (_canonical_label(x) for x in raw) if label)


def _is_own_drift(entry: ModelCriteriaDriftEntry, delivers: frozenset[str]) -> bool:
    if not delivers or _canonical_label(entry.label) in delivers:
        return True
    return entry.kind in _OWN_DRIFT_KINDS or entry.pinned


def drift_entries(result: Mapping[str, Any]) -> tuple[ModelCriteriaDriftEntry, ...]:
    """The check's drift entries of a blocked verdict, one per (ticket, criterion); () when the verdict
    cannot be attributed whole: not drift, a ticket the check could not read, or a drifted ticket with no entry."""
    tickets = result.get("tickets")
    if (
        result.get("verdict") != "drift"
        or not isinstance(tickets, (list, tuple))
        or not tickets
    ):
        return ()
    out: list[ModelCriteriaDriftEntry] = []
    for t in tickets:
        if not isinstance(t, Mapping) or t.get("verdict") not in (
            "drift",
            "pass",
            "not_engaged",
        ):
            return ()
        if t.get("verdict") != "drift":
            continue
        entries = t.get("drift")
        if not isinstance(entries, (list, tuple)) or not entries:
            return ()
        for d in entries:
            if not isinstance(d, Mapping):
                return ()
            out.append(
                ModelCriteriaDriftEntry(
                    ticket=str(t.get("ticket_id") or ""),
                    contract_path=str(t.get("contract_path") or ""),
                    kind=str(d.get("kind") or ""),
                    label=str(d.get("label") or ""),
                    item_ids=tuple(str(i) for i in d.get("item_ids") or ()),
                    pinned=bool(d.get("pinned_hash")),
                )
            )
    return tuple(out)


def _names_any(text: str, names: Iterable[str]) -> bool:
    return any(
        re.search(rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_-])", text)
        for n in names
        if n
    )


def _criteria_view(key: str, entry: Any) -> Any:
    inert = _INERT_KEYS.get(key)
    if not inert or not isinstance(entry, Mapping):
        return entry
    return {k: v for k, v in entry.items() if k not in inert}


def contract_keeps_base(
    base: Mapping[str, Any], head: Mapping[str, Any], names: Iterable[str]
) -> bool:
    """Whether the head's contract is the base's plus entries naming none of ``names``."""
    names = tuple(names)
    for key, before in base.items():
        if key not in head:
            return False
        after = head[key]
        if isinstance(before, list):
            if not isinstance(after, list):
                return False
            had = Counter(_canon(_criteria_view(key, x)) for x in before)
            viewed = [(_canon(_criteria_view(key, x)), x) for x in after]
            has = Counter(view for view, _x in viewed)
            gained = has - had
            if any(has[k] < n for k, n in had.items()) or any(
                _names_any(_canon(x), names) for view, x in viewed if view in gained
            ):
                return False
        elif _canon(before) != _canon(after):
            return False
    return not any(
        _names_any(_canon({key: head[key]}), names) for key in head.keys() - base.keys()
    )


def undelivered_drift(
    contracts: Mapping[str, Mapping[str, Any] | None],
    drift: Iterable[ModelCriteriaDriftEntry],
) -> list[ModelCriteriaDriftEntry] | None:
    """The entries no criterion of the change's ``delivers`` list owns, or None when a drifted ticket's
    head contract is unread."""
    entries = list(drift)
    if not entries:
        return None
    delivers: dict[str, frozenset[str]] = {}
    for d in entries:
        if not _TICKET_ID_RE.fullmatch(d.ticket):
            return None
        if d.ticket not in delivers:
            doc = contracts.get(d.ticket)
            if doc is None:
                return None
            delivers[d.ticket] = _delivers_of(doc)
    return [d for d in entries if not _is_own_drift(d, delivers[d.ticket])]


def drift_inherited_from_base(
    merge_base: str | None,
    head_contracts: Mapping[str, Mapping[str, Any] | None],
    base_contracts: Mapping[str, Mapping[str, Any] | None],
    drift: Iterable[ModelCriteriaDriftEntry],
) -> str | None:
    """The merge base when every entry is the base's own, else None (anything unread keeps the hold)."""
    entries = list(drift)
    if not entries or merge_base is None or not _SHA_RE.fullmatch(merge_base):
        return None
    names: dict[str, set[str]] = {}
    for d in entries:
        if not _TICKET_ID_RE.fullmatch(d.ticket) or not d.label or not all(d.item_ids):
            return None
        names.setdefault(d.ticket, set()).update([d.label, *d.item_ids])
    for ticket, drifted in names.items():
        base_doc, head_doc = base_contracts.get(ticket), head_contracts.get(ticket)
        if base_doc is None or head_doc is None:
            return None
        if not contract_keeps_base(base_doc, head_doc, drifted):
            return None
    return merge_base


def _drift_what(drift: Iterable[ModelCriteriaDriftEntry]) -> str:
    return "; ".join(
        f"{d.ticket} {d.label} {d.kind}"
        + (f" (items {', '.join(d.item_ids)})" if d.item_ids else "")
        for d in drift
    )


class HandlerPrLandingCriteriaHold:
    """The criteria hold: what the check's merge block means for this merge."""

    def handle(self, request: ModelCriteriaHoldInput) -> ModelCriteriaHoldResult:
        blocked = request.blocked
        drift = drift_entries(request.check_result)
        if (
            not blocked
            or "CRITERIA_DRIFT" not in blocked
            or not drift
            or not request.base_key
            or blocked.startswith(_NOT_DRIFT_PREFIXES)
        ):
            return ModelCriteriaHoldResult(hold=blocked, drift=drift)
        undelivered = undelivered_drift(request.head_contracts, drift) or []
        own = [d for d in drift if d not in undelivered]
        undelivered_row: ModelCriteriaHoldRow | None = None
        if undelivered:
            what = _drift_what(undelivered)
            undelivered_row = ModelCriteriaHoldRow(
                kind=CRITERIA_UNDELIVERED_KIND,
                outcome="undelivered",
                subject=request.subject,
                head_sha=request.head_sha,
                base=request.base_key,
                criteria_drift=tuple(undelivered),
                detail=(
                    f"criteria drift on criteria this change does not deliver (its contract's delivers list): {what}; "
                    "they are the work of the changes that deliver them and the ticket closer still requires them"
                )[:_DETAIL_MAX],
            )
            if not own:
                return ModelCriteriaHoldResult(
                    hold="", drift=drift, rows=(undelivered_row,)
                )
        merge_base = drift_inherited_from_base(
            request.merge_base, request.head_contracts, request.base_contracts, own
        )
        if merge_base is None:
            return ModelCriteriaHoldResult(hold=blocked, drift=drift)
        rows: list[ModelCriteriaHoldRow] = [undelivered_row] if undelivered_row else []
        rows.append(
            ModelCriteriaHoldRow(
                kind=CRITERIA_INHERITED_KIND,
                outcome="inherited",
                subject=request.subject,
                head_sha=request.head_sha,
                base=request.base_key,
                merge_base=merge_base,
                criteria_drift=tuple(own),
                detail=(
                    f"criteria drift inherited from the merge base {merge_base[:12]} of {request.base_key}: "
                    f"{_drift_what(own)}; the head adds none and the merge goes; the drift is the base contract's to retire"
                )[:_DETAIL_MAX],
            )
        )
        return ModelCriteriaHoldResult(hold="", drift=drift, rows=tuple(rows))
