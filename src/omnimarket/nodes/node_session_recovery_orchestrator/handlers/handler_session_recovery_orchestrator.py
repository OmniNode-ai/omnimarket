# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render one bounded block of in-force holds, rulings, asks, promises and unruled captures.

Pure and read-only: the synchronous phase appends no ledger row. "In force" is not re-derived here;
the rows go through the work-ledger fold and ``close_relationships`` (the fold the context ledger
source uses), which closes a superseded entity and expires a timed HOLD. A HOLD that predates the
window and is unreleased is in; a ruling or consent is in when it opened inside the window and is
not superseded; an amendment is rendered beside its base item and never as an item of its own.

Mandatory kinds (hold, ruling, consent, open question, promise, unruled capture) are each shown by
stamp with their quote. Open claims are discretionary: a soft budget cuts them to a count. Three
limits bound the block: the soft budget (discretionary only), a render ceiling past which mandatory
items degrade to a stamp and their first 80 characters, and a hard limit past which the
lowest-priority kinds are dropped, oldest first, and replaced by one line per kind with its count
and the reader command. A cut or dropped item is always counted by kind.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from omnimarket.handlers.work_ledger_fold import (
    WorkLedgerFoldError,
    apply_ops,
    close_relationships,
    fold_row,
    links_for_rows,
    parse_stamp,
)
from omnimarket.models.model_work_ledger_fold_request import (
    ModelWorkLedgerFoldRequest,
)

from ..models.model_session_recovery import (
    ModelCaptureItem,
    ModelSessionRecoveryRequest,
    ModelSessionRecoveryResult,
)
from ..protocols.protocol_recovery_readers import (
    ProtocolCaptureReader,
    ProtocolDueReader,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
CAPTURE_READER_PROTOCOL: type[Any] = ProtocolCaptureReader
DUE_READER_PROTOCOL: type[Any] = ProtocolDueReader

#: Kinds in priority order; every kind but ``open_claim`` is mandatory.
KIND_ORDER: tuple[str, ...] = (
    "hold",
    "ruling",
    "consent",
    "open_question",
    "promise",
    "unruled_capture",
    "open_claim",
)
MANDATORY_KINDS: frozenset[str] = frozenset(KIND_ORDER[:-1])

QUOTE_FULL_CHARS = 1000
QUOTE_EDGE_CHARS = 500
CHAT_EDGE_CHARS = 160
DEGRADED_CHARS = 80
DROP_LINE_RESERVE_CHARS = 260
READER_COMMAND = "onex-ledger index --since {since}"

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CELL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*=")


def validate_reviewed_range(reviewed: str, prompt_ids: Sequence[str]) -> None:
    """Accept ``<first>..<last>`` only as the ``operator-ruling --reviewed`` check does.

    Both bounds are prompt uuids, both are prompts of the session, and the range is not reversed.
    """
    bounds = reviewed.split("..")
    if len(bounds) != 2 or not all(_UUID_RE.match(b) for b in bounds):
        raise ValueError(
            f"--reviewed {reviewed!r} is not <first prompt uuid>..<last prompt uuid>"
        )
    order = list(prompt_ids)
    for bound in bounds:
        if bound not in order:
            raise ValueError(f"{bound} is not an operator prompt of this session")
    if order.index(bounds[0]) > order.index(bounds[1]):
        raise ValueError(f"the range {reviewed} ends before it starts in capture order")


def _tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _cells(raw_row: str) -> list[str]:
    return [c.strip() for c in raw_row.split(" | ")]


def _free_text(raw_row: str) -> str:
    """The cells of a row after the type that are not ``key=value`` cells."""
    return " | ".join(c for c in _cells(raw_row)[2:] if not _CELL_RE.match(c))


def _cell_value(raw_row: str, key: str) -> str | None:
    for cell in _cells(raw_row)[2:]:
        if cell.startswith(f"{key}="):
            return cell[len(key) + 1 :].strip().strip('"')
    return None


def _edge_cut(text: str, edge: int, note: str) -> str:
    return f"{text[:edge]} [cut: {len(text) - 2 * edge} chars] {note} {text[-edge:]}"


def _quote(text: str) -> str:
    if len(text) <= QUOTE_FULL_CHARS:
        return text
    return _edge_cut(text, QUOTE_EDGE_CHARS, "(whole text: see the ledger row)")


def _as_ids(value: object) -> tuple[str, ...]:
    return tuple(str(v) for v in value) if isinstance(value, tuple) else ()


def _later_first(stamp: str) -> tuple[int, ...]:
    """Sort key putting later stamps first inside a kind."""
    return tuple(-ord(c) for c in stamp)


@dataclass(frozen=True)
class _Item:
    kind: str
    stamp: str
    full: str
    degraded: str


def _line(kind: str, stamp: str, text: str) -> str:
    return f"- [{kind}] {stamp}: {text}" if text else f"- [{kind}] {stamp}"


def _item(kind: str, stamp: str, text: str) -> _Item:
    return _Item(
        kind=kind,
        stamp=stamp,
        full=_line(kind, stamp, text),
        degraded=_line(kind, stamp, text[:DEGRADED_CHARS]),
    )


class HandlerSessionRecoveryOrchestrator:
    """Compose the ledger fold, the capture reader and the due reader into one block."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _readers(self) -> tuple[ProtocolCaptureReader, ProtocolDueReader]:
        capture: ProtocolCaptureReader = self._container.get_service(
            CAPTURE_READER_PROTOCOL
        )
        due: ProtocolDueReader = self._container.get_service(DUE_READER_PROTOCOL)
        return capture, due

    # -- item collection -------------------------------------------------

    def _ledger_items(
        self, request: ModelSessionRecoveryRequest
    ) -> tuple[list[_Item], list[_Item], str]:
        window_from = parse_stamp(request.window_from)
        as_of = parse_stamp(request.as_of)
        state: dict[str, dict[str, object]] = {}
        raw_by_row: dict[str, str] = {}
        rows = [r for r in request.ledger_rows if r.strip() and not r.startswith("#")]
        for raw in rows:
            try:
                result = fold_row(ModelWorkLedgerFoldRequest(raw_row=raw))
            except WorkLedgerFoldError:
                continue
            raw_by_row[result.row.row_id] = raw
            apply_ops(state, result.ops)
        closure, _unresolved = close_relationships(
            state, links_for_rows(rows), as_of=as_of
        )
        amendment_rows = {
            row_id for e in closure.values() for row_id in _as_ids(e["amended_by"])
        }
        mandatory: list[_Item] = []
        claims: list[_Item] = []
        for key, entity in closure.items():
            if not entity["is_open"]:
                continue
            opened_at = entity["opened_at"]
            row_id = str(entity["opened_row_id"])
            raw = raw_by_row.get(row_id, "")
            kind = str(entity["kind"])
            if kind == "hold":
                surface = _cell_value(raw, "surface")
                parts = [f"surface={surface}" if surface else "", _free_text(raw)]
                text = " ".join(p for p in parts if p)
                mandatory.append(_item("hold", key.removeprefix("hold:"), text))
            elif kind in ("ruling", "consent"):
                if row_id in amendment_rows:
                    continue
                if not isinstance(opened_at, datetime) or opened_at < window_from:
                    continue
                text = _quote(_free_text(raw))
                for amend_id in _as_ids(entity["amended_by"]):
                    amend_raw = raw_by_row.get(amend_id, "")
                    stamp = _cells(amend_raw)[0] if amend_raw else amend_id
                    text += f" || amended by {stamp}: {_quote(_free_text(amend_raw))}"
                stamp = _cells(raw)[0] if raw else key
                mandatory.append(_item(kind, stamp, text))
            elif kind == "msg":
                question = _cell_value(raw, "question")
                to = str(entity["scope_to"] or "")
                if question and "operator" in to.split(","):
                    mandatory.append(
                        _item(
                            "open_question",
                            key.removeprefix("msg:"),
                            _quote(question),
                        )
                    )
            elif kind == "claim":
                ticket = entity["ticket"] or "-"
                claims.append(
                    _item("open_claim", key.removeprefix("claim:"), f"ticket={ticket}")
                )
        ruling_text = " ".join(r for r in raw_by_row.values() if " | RULING | " in r)
        return mandatory, claims, ruling_text

    def _capture_items(
        self,
        request: ModelSessionRecoveryRequest,
        ruling_text: str,
        capture_reader: ProtocolCaptureReader,
    ) -> tuple[list[_Item], tuple[ModelCaptureItem, ...]]:
        captures = tuple(
            sorted(
                capture_reader.read_captures(request.window_from),
                key=lambda c: c.said_at,
            )
        )
        items: list[_Item] = []
        for cap in captures:
            if cap.prompt_id in ruling_text:
                continue
            ref = f"id={cap.prompt_id}"
            if cap.kind == "chat":
                text = (
                    cap.text
                    if len(cap.text) <= 2 * CHAT_EDGE_CHARS
                    else f"{cap.text[:CHAT_EDGE_CHARS]} [...] {cap.text[-CHAT_EDGE_CHARS:]}"
                )
                body = f"{ref} index: {text}"
            elif len(cap.text) <= QUOTE_FULL_CHARS:
                body = f"{ref} {cap.text}"
            else:
                note = f"(whole prompt: {READER_COMMAND.format(since=cap.said_at)})"
                body = f"{ref} {_edge_cut(cap.text, QUOTE_EDGE_CHARS, note)}"
            items.append(_item("unruled_capture", cap.said_at, f"no ruling; {body}"))
        return items, captures

    def _promise_items(
        self, request: ModelSessionRecoveryRequest, due_reader: ProtocolDueReader
    ) -> list[_Item]:
        out: list[_Item] = []
        for p in due_reader.read_promises(request.session_lane, request.as_of):
            if p.state == "acked":
                continue
            extra = f"due={p.due}" if p.due else f"condition={p.condition}"
            out.append(
                _item("promise", p.stamp, f"{p.state} {extra}: {_quote(p.text)}")
            )
        return out

    # -- rendering -------------------------------------------------------

    def handle(
        self, request: ModelSessionRecoveryRequest
    ) -> ModelSessionRecoveryResult:
        mandatory, claims, ruling_text = self._ledger_items(request)
        capture_reader, due_reader = self._readers()
        capture_items, captures = self._capture_items(
            request, ruling_text, capture_reader
        )
        mandatory.extend(self._promise_items(request, due_reader))
        mandatory.extend(capture_items)
        rank = {k: i for i, k in enumerate(KIND_ORDER)}
        mandatory.sort(key=lambda i: (rank[i.kind], i.stamp))
        claims.sort(key=lambda i: i.stamp)

        reader = READER_COMMAND.format(since=request.window_from)
        prompt_ids = [c.prompt_id for c in captures]
        reviewed: str | None = None
        if prompt_ids:
            reviewed = f"{prompt_ids[0]}..{prompt_ids[-1]}"
            validate_reviewed_range(reviewed, request.prompt_ids or prompt_ids)
        trailer = (
            f"[recovery-trailer] reviewed={reviewed or 'none'} "
            f"ledger_seq={request.ledger_seq} as_of={request.as_of}"
        )
        header = (
            f"[recovery] session={request.session_lane} "
            f"window_from={request.window_from} as_of={request.as_of}"
        )
        footer = f"Reader command for anything cut or dropped: {reader}"

        degraded: dict[str, int] = {}
        counted: dict[str, int] = {}
        dropped: dict[str, int] = {}

        def size(lines: Sequence[str]) -> int:
            return len("\n".join([header, *lines, footer, trailer])) + 1

        # Soft budget binds the discretionary kinds only.
        room = request.soft_budget_tokens * 4 - size([i.full for i in mandatory])
        shown_claims: list[_Item] = []
        for claim in claims:
            if len(claim.full) + 1 <= room:
                shown_claims.append(claim)
                room -= len(claim.full) + 1
        if len(shown_claims) < len(claims):
            counted["open_claim"] = len(claims) - len(shown_claims)
        shown = list(mandatory)

        def count_lines() -> list[str]:
            n = counted.get("open_claim", 0)
            return (
                [f"- [open_claim] {n} cut to a count; list them: {reader}"] if n else []
            )

        def current() -> list[str]:
            return [
                *(i.full for i in shown),
                *(c.full for c in shown_claims),
                *count_lines(),
            ]

        # Render ceiling: mandatory items degrade to a stamp and their first 80 characters.
        if size(current()) > request.render_ceiling_tokens * 4:
            for i in mandatory:
                if i.degraded != i.full:
                    degraded[i.kind] = degraded.get(i.kind, 0) + 1
            shown = [_Item(i.kind, i.stamp, i.degraded, i.degraded) for i in mandatory]
        # Hard limit: keep by priority (newest first inside a kind), drop the rest with counts.
        hard_chars = request.hard_limit_tokens * 4
        if size(current()) > hard_chars:
            if claims:
                shown_claims = []
                counted["open_claim"] = len(claims)
            used = size(count_lines()) + DROP_LINE_RESERVE_CHARS * len(KIND_ORDER)
            kept: list[_Item] = []
            overflow = False
            for item in sorted(
                shown, key=lambda i: (rank[i.kind], _later_first(i.stamp))
            ):
                cost = len(item.full) + 1
                if overflow or used + cost > hard_chars:
                    overflow = True
                    dropped[item.kind] = dropped.get(item.kind, 0) + 1
                    continue
                used += cost
                kept.append(item)
            shown = sorted(kept, key=lambda i: (rank[i.kind], i.stamp))
        drop_lines = [
            f"- [dropped] {kind}: {n} not shown; list them: {reader} --kind {kind}"
            for kind, n in sorted(dropped.items(), key=lambda kv: rank[kv[0]])
        ]
        block = "\n".join([header, *current(), *drop_lines, footer, trailer]) + "\n"
        rendered: dict[str, int] = {}
        for i in (*shown, *shown_claims):
            rendered[i.kind] = rendered.get(i.kind, 0) + 1
        return ModelSessionRecoveryResult(
            block=block,
            trailer=trailer,
            reviewed_range=reviewed,
            rendered_by_kind=rendered,
            counted_by_kind=counted,
            dropped_by_kind=dropped,
            degraded_by_kind=degraded,
            estimated_tokens=_tokens(block),
        )


__all__: list[str] = [
    "KIND_ORDER",
    "MANDATORY_KINDS",
    "HandlerSessionRecoveryOrchestrator",
    "validate_reviewed_range",
]
