# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The session recovery renderer (OMN-27484): one bounded block of what is in force.

Pure: no file, clock, bus or ledger write. The ledger text is folded with the
shared work-ledger fold (``close_relationships``), so "in force" is the same
reading the context ledger source uses. Captures and promises come through two
typed ports the container provides (the capture reader and the due reader), which are fakes in tests.

Three limits bind the block. A soft budget cuts only the discretionary kinds
(open claims) to a count. A render ceiling past which every mandatory item
degrades to its stamp and first 80 characters. A hard limit past which items
are dropped, lowest priority first and oldest first within a kind, and replaced
by one line per kind giving the count.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from omnimarket.handlers.work_ledger_fold import (
    apply_ops,
    close_relationships,
    fold_row,
    links_for_rows,
    parse_stamp,
)
from omnimarket.models.model_work_ledger_fold_request import (
    ModelWorkLedgerFoldRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelCapture,
    ModelPromise,
    ModelSessionRecoveryRequest,
    ModelSessionRecoveryResult,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolCaptureReader,
    ProtocolPromiseReader,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
CAPTURE_READER_PROTOCOL: type[Any] = ProtocolCaptureReader
PROMISE_READER_PROTOCOL: type[Any] = ProtocolPromiseReader

# Priority, most important first (the contract's ``priority``); open_claim is discretionary.
PRIORITY: tuple[str, ...] = (
    "hold",
    "ruling",
    "consent",
    "open_question",
    "overdue_promise",
    "promise",
    "unruled_capture",
    "open_claim",
)
DISCRETIONARY: frozenset[str] = frozenset({"open_claim"})
QUOTE_LIMIT = 1000
QUOTE_HEAD_TAIL = 500
CHAT_HEAD_TAIL = 160
DEGRADED_CHARS = 80
_CELL = re.compile(r"^([A-Za-z][\w-]*)=(.*)$")
_PAGE_HINT = "read the rest with the ledger query reader, kind="


@dataclass(frozen=True)
class _Row:
    stamp: str
    row_type: str
    cells: dict[str, str]
    text: str
    raw: str


@dataclass
class _Item:
    kind: str
    stamp: str
    full: str
    short: str
    amendments: list[str] = field(default_factory=list)

    def line(self, degraded: bool) -> str:
        return self.short if degraded else self.full


def _parse_rows(ledger_text: str) -> list[_Row]:
    rows: list[_Row] = []
    for raw in ledger_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(" | ")]
        if len(parts) < 2:
            continue
        cells: dict[str, str] = {}
        text: list[str] = []
        for part in parts[2:]:
            match = _CELL.match(part)
            if match:
                cells.setdefault(match.group(1), match.group(2))
            else:
                text.append(part)
        rows.append(_Row(parts[0], parts[1], cells, " | ".join(text), line))
    return rows


def _entity_key(row: _Row) -> str | None:
    lane = row.cells.get("lane", "")
    if row.row_type == "HOLD":
        return f"hold:{row.cells.get('id', '')}"
    if row.row_type == "MSG":
        return f"msg:{row.cells.get('id', '')}"
    if row.row_type == "RULING":
        return f"ruling:{row.stamp}:{lane}"
    if row.row_type == "OPERATOR-CONSENT":
        return f"consent:{row.stamp}:{lane}"
    if row.row_type == "CLAIM":
        return f"claim:{lane}"
    return None


def _squash(text: str) -> str:
    return " ".join(text.split())


def _quote(text: str, reader_hint: str) -> str:
    text = _squash(text)
    if len(text) <= QUOTE_LIMIT:
        return text
    cut = len(text) - 2 * QUOTE_HEAD_TAIL
    return (
        f"{text[:QUOTE_HEAD_TAIL]} [cut {cut} characters; {reader_hint}] "
        f"{text[-QUOTE_HEAD_TAIL:]}"
    )


def _chat_index(text: str) -> str:
    text = _squash(text)
    if len(text) <= 2 * CHAT_HEAD_TAIL:
        return text
    return f"{text[:CHAT_HEAD_TAIL]} [...] {text[-CHAT_HEAD_TAIL:]}"


def _short(stamp: str, label: str, text: str) -> str:
    return f"- {stamp} {label} {_squash(text)[:DEGRADED_CHARS]}"


def _tokens(text: str) -> int:
    return len(text) // 4


class HandlerSessionRecovery:
    """Render the recovery block: ``handle(request) -> result``."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _captures(self) -> ProtocolCaptureReader:
        reader: ProtocolCaptureReader = self._container.get_service(
            CAPTURE_READER_PROTOCOL
        )
        return reader

    @property
    def _promises(self) -> ProtocolPromiseReader:
        reader: ProtocolPromiseReader = self._container.get_service(
            PROMISE_READER_PROTOCOL
        )
        return reader

    def handle(
        self, request: ModelSessionRecoveryRequest
    ) -> ModelSessionRecoveryResult:
        rows = _parse_rows(request.ledger_text)
        items = self._ledger_items(rows, request)
        captures = self._captures.captures(request.window_from)
        items.extend(self._promise_items(request))
        ruled = {
            r.cells["capture"]
            for r in rows
            if r.row_type == "RULING" and "capture" in r.cells
        }
        ordered = sorted(captures, key=lambda c: c.stamp)
        items.extend(self._capture_item(c) for c in ordered if c.prompt_id not in ruled)
        trailer = self._trailer(ordered, len(rows), request)
        return self._render(items, trailer, request)

    # -- items ----------------------------------------------------------------

    def _ledger_items(
        self, rows: list[_Row], request: ModelSessionRecoveryRequest
    ) -> list[_Item]:
        state: dict[str, dict[str, object]] = {}
        raws: list[str] = []
        for row in rows:
            try:
                result = fold_row(ModelWorkLedgerFoldRequest(raw_row=row.raw))
            except ValueError:
                continue
            apply_ops(state, result.ops)
            raws.append(row.raw)
        closed, _ = close_relationships(state, links_for_rows(raws), as_of=request.now)

        def live(row: _Row) -> bool:
            key = _entity_key(row)
            entity = closed.get(key) if key else None
            return bool(entity and entity.get("is_open") and not entity.get("expired"))

        in_window = parse_stamp
        rulings: list[_Row] = []
        items: list[_Item] = []
        for row in rows:
            if not live(row):
                continue
            if row.row_type == "HOLD":
                label = f"HOLD surface={row.cells.get('surface', '?')} lane={row.cells.get('lane', '?')}"
                items.append(self._row_item("hold", row, label))
            elif row.row_type in {"RULING", "OPERATOR-CONSENT"}:
                if in_window(row.stamp) >= request.window_from:
                    rulings.append(row)
            elif (
                row.row_type == "MSG"
                and row.cells.get("to") == "operator"
                and "question" in row.cells
            ):
                if in_window(row.stamp) >= request.window_from:
                    label = f"QUESTION {row.cells['question']}"
                    items.append(self._row_item("open_question", row, label))
            elif row.row_type == "CLAIM":
                label = f"CLAIM lane={row.cells.get('lane', '?')} ticket={row.cells.get('ticket', '?')}"
                items.append(self._row_item("open_claim", row, label))
        items.extend(self._ruling_items(rulings))
        return items

    def _ruling_items(self, rows: list[_Row]) -> list[_Item]:
        """One item per RULING or consent; an amendment hangs under a listed target.

        ``amends=`` may list several stamps and may name another amendment. A row
        with no listed target is its own item, so none leaves the block.
        """
        host_of: dict[str, _Item] = {}
        items: list[_Item] = []
        for row in sorted(rows, key=lambda r: r.stamp):
            host: _Item | None = None
            if row.row_type == "RULING":
                targets = row.cells.get("amends", "").split(",")
                host = next(
                    (host_of[t.strip()] for t in targets if t.strip() in host_of), None
                )
            if host is None:
                kind = "ruling" if row.row_type == "RULING" else "consent"
                host = self._row_item(kind, row, row.row_type)
                items.append(host)
            else:
                host.full += f" | amended {row.stamp}: {_quote(row.text, 'ledger')}"
                host.short += f" amended {row.stamp}"
                host.amendments.append(row.stamp)
            host_of[row.stamp] = host
        return items

    @staticmethod
    def _row_item(kind: str, row: _Row, label: str) -> _Item:
        text = row.text or row.cells.get("scope", "")
        hint = f"{_PAGE_HINT}{kind}"
        return _Item(
            kind=kind,
            stamp=row.stamp,
            full=f"- {row.stamp} {label}: {_quote(text, hint)}",
            short=_short(row.stamp, label, text),
        )

    def _promise_items(self, request: ModelSessionRecoveryRequest) -> list[_Item]:
        items: list[_Item] = []
        for promise in self._promises.promises(request.session_lane, request.now):
            if promise.status == "acked":
                continue
            items.append(self._promise_item(promise))
        return items

    @staticmethod
    def _promise_item(promise: ModelPromise) -> _Item:
        when = (
            f"due {promise.due}"
            if promise.due
            else f"after {promise.condition or 'unstated condition'}"
        )
        label = f"PROMISE[{promise.status}] {when}"
        kind = "overdue_promise" if promise.status == "overdue" else "promise"
        return _Item(
            kind,
            promise.stamp,
            f"- {promise.stamp} {label}: {_quote(promise.text, _PAGE_HINT + kind)}",
            _short(promise.stamp, label, promise.text),
        )

    def _capture_item(self, capture: ModelCapture) -> _Item:
        label = f"CAPTURE[{capture.kind or 'unclassified'}] id={capture.prompt_id}"
        hint = f"{_PAGE_HINT}unruled_capture id={capture.prompt_id}"
        quote = (
            _chat_index(capture.text)
            if capture.kind == "chat"
            else _quote(capture.text, hint)
        )
        return _Item(
            "unruled_capture",
            capture.stamp,
            f"- {capture.stamp} {label}: {quote}",
            _short(capture.stamp, label, capture.text),
        )

    # -- trailer and render -----------------------------------------------------

    @staticmethod
    def _trailer(
        ordered: list[ModelCapture],
        row_count: int,
        request: ModelSessionRecoveryRequest,
    ) -> str:
        reviewed = (
            f"{ordered[0].prompt_id}..{ordered[-1].prompt_id}" if ordered else "none"
        )
        return "\n".join(
            [
                "--- recovery trailer ---",
                f"reviewed: {reviewed}",
                f"ledger_rows: {row_count}",
                f"window_from: {request.window_from.strftime('%Y-%m-%dT%H:%M:%SZ')}",
            ]
        )

    def _render(
        self, items: list[_Item], trailer: str, request: ModelSessionRecoveryRequest
    ) -> ModelSessionRecoveryResult:
        rank = {kind: i for i, kind in enumerate(PRIORITY)}
        items.sort(key=lambda it: (rank[it.kind], it.stamp))
        dropped: dict[str, int] = {}
        mandatory = [it for it in items if it.kind not in DISCRETIONARY]
        optional = [it for it in items if it.kind in DISCRETIONARY]
        head = "RECOVERY BLOCK (in force, by stamp)"

        def size(batch: list[_Item], degraded: bool) -> int:
            return sum(len(it.line(degraded)) + 1 for it in batch)

        base = len(head) + len(trailer) + 2
        degraded = (
            _tokens("x" * (base + size(mandatory, False)))
            > request.render_ceiling_tokens
        )
        if (
            _tokens("x" * (base + size(mandatory, degraded) + size(optional, degraded)))
            > request.soft_budget_tokens
            and optional
        ):
            dropped["open_claim"] = len(optional)
            optional = []

        # Hard limit: drop lowest priority first, oldest first within a kind.
        reserve = 160 * len(PRIORITY)
        room = request.hard_limit_tokens * 4 - base - reserve
        kept = list(mandatory) + optional
        if size(kept, degraded) > room:
            for victim in sorted(kept, key=lambda it: (-rank[it.kind], it.stamp)):
                if size(kept, degraded) <= room:
                    break
                kept.remove(victim)
                dropped[victim.kind] = dropped.get(victim.kind, 0) + 1
        kept.sort(key=lambda it: (rank[it.kind], it.stamp))

        lines = [head, *(it.line(degraded) for it in kept)]
        for kind, count in dropped.items():
            lines.append(f"- dropped {count} {kind}: {_PAGE_HINT}{kind}")
        lines.append(trailer)
        block = "\n".join(lines)
        stamps = tuple(dict.fromkeys(self._stamps(kept, degraded)))
        return ModelSessionRecoveryResult(
            block=block,
            trailer=trailer,
            dropped=dropped,
            stamps=stamps,
            degraded=degraded,
        )

    @staticmethod
    def _stamps(kept: list[_Item], degraded: bool) -> list[str]:
        out: list[str] = []
        for it in kept:
            out.append(it.stamp)
            line = it.line(degraded)
            out.extend(a for a in it.amendments if a in line)
        return out


__all__ = ["HandlerSessionRecovery"]
