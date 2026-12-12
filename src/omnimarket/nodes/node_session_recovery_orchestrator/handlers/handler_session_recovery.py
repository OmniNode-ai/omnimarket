# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The session recovery renderer: one bounded block of what is in force (OMN-27484, plan task RC.6).

After a compaction the next context needs every operator rule, every open decision, every promise the session
made and every operator word nobody ruled on. This handler reads none of it itself: the caller hands over the
ledger text, the queued outbox rows, the captured prompts and the live lanes, and the handler decides what the
block holds. "In force" is not re-derived here. The rows go through the work-ledger fold and
``close_relationships``, the same fold the ledger context source uses, which closes a superseded entity and
expires a timed HOLD; an amendment or a correction stays beside its target and closes nothing.

Budget contract (contract.yaml, tested): the mandatory kinds are never cut to a count while they fit the hard
limit; a soft budget binds only the discretionary kinds; past the render ceiling every mandatory item degrades
to its stamp and first 80 characters; past the hard limit the oldest mandatory items are dropped and counted by
kind with the paged reader command. A drop is always printed.

The synchronous phase writes nothing: ``rows_to_append`` is always empty. The second operator addition
(``mode="index"``) renders one compact entry per ledger row and a rollup of at most 60 lines with one lookup
command.

Pure: no file, clock, bus or model call.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta

from omnimarket.enums.enum_work_ledger_entity_kind import (
    EnumWorkLedgerEntityKind,
    EnumWorkLedgerStateOp,
)
from omnimarket.handlers.work_ledger_fold import (
    SHARED_WORK_LEDGER_FOLD_MEMO,
    apply_ops,
    close_relationships,
)
from omnimarket.models.model_work_ledger_fold_result import ModelWorkLedgerLink
from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery import (
    ModelCaptureRecord,
    ModelSessionRecoveryRequest,
    ModelSessionRecoveryResult,
)

PRIORITY = (
    "hold",
    "ruling",
    "consent",
    "open_question",
    "overdue_promise",
    "unruled_capture",
    "open_claim",
    "dead_lane",
)
DISCRETIONARY = frozenset({"open_claim", "dead_lane"})
QUOTE_FULL = 1000
QUOTE_EDGE = 500
CHAT_EDGE = 160
DEGRADED_CHARS = 80
INDEX_TEXT_CHARS = 60
INDEX_ENTRY_CAP = 200
ROLLUP_LINE_CAP = 60
READ_ONE = "onex ledger-query --stamp"
READ_KIND = "onex ledger-query --kind"
STAMP_FMT = "%Y-%m-%dT%H:%M:%SZ"


@dataclass(frozen=True)
class _Item:
    kind: str
    stamp: str
    status: str
    lane: str
    ticket: str
    quote: str
    prompt_id: str = ""
    queued: bool = False
    chat: bool = False


def tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def reviewed_range_refusal(rng: str, captured_ids: list[str]) -> str | None:
    """None when ``rng`` is ``<first>..<last>`` of captured prompt ids in capture order, else why not."""
    bounds = rng.split("..")
    if len(bounds) != 2:
        return f"{rng!r} is not <first prompt id>..<last prompt id>"
    for bound in bounds:
        if bound not in captured_ids:
            return f"{bound} is not a captured prompt of this session"
    if captured_ids.index(bounds[0]) > captured_ids.index(bounds[1]):
        return f"the range {rng} ends before it starts in capture order"
    return None


def _cells(raw: str) -> list[str]:
    return [c.strip() for c in raw.split(" | ")]


def _cell(cells: list[str], key: str) -> str:
    prefix = f"{key}="
    for cell in cells[2:]:
        if cell.startswith(prefix):
            return cell[len(prefix) :].strip().strip('"')
    return ""


def _quote(text: str, stamp: str) -> str:
    text = " ".join(text.split())
    if len(text) <= QUOTE_FULL:
        return text
    cut = len(text) - 2 * QUOTE_EDGE
    return (
        f"{text[:QUOTE_EDGE]} [cut: {cut} chars; read whole: {READ_ONE} {stamp}] "
        f"{text[-QUOTE_EDGE:]}"
    )


def _line(item: _Item) -> str:
    mark = " [queued]" if item.queued else ""
    status = f" [{item.status}]" if item.status else ""
    who = " ".join(x for x in (item.lane, item.ticket) if x)
    ident = f" {item.prompt_id}" if item.prompt_id else ""
    return f"{item.stamp} {item.kind}{status}{mark}{ident} {who}: {item.quote}".replace(
        "  ", " "
    )


def _short(item: _Item) -> str:
    quote = " ".join(item.quote.split())[:DEGRADED_CHARS]
    ident = f" {item.prompt_id}" if item.prompt_id else ""
    return f"{item.stamp} {item.kind}{ident}: {quote}"


def _capture_item(cap: ModelCaptureRecord) -> _Item:
    text = " ".join(cap.text.split())
    chat = cap.kind == "chat"
    if chat:
        body = (
            text
            if len(text) <= 2 * CHAT_EDGE
            else f"{text[:CHAT_EDGE]} ... {text[-CHAT_EDGE:]}"
        )
        quote = f"(chat, no ruling) {body}"
    else:
        quote = f"(no ruling) {_quote(cap.text, cap.said_at)}"
    return _Item(
        "unruled_capture",
        cap.said_at,
        "",
        "",
        "",
        quote,
        prompt_id=cap.prompt_id,
        chat=chat,
    )


class HandlerSessionRecovery:
    """Renders the recovery block, or the ledger index rollup, from rows the caller read."""

    def handle(
        self, request: ModelSessionRecoveryRequest
    ) -> ModelSessionRecoveryResult:
        if request.mode == "index":
            return self._index(request)
        return self._block(request)

    # ------------------------------------------------------------------ block

    def _items(
        self, request: ModelSessionRecoveryRequest
    ) -> tuple[list[_Item], int, list[str]]:
        queued_rows = [r for r in request.outbox_rows if r.strip()]
        raw_rows = [r for r in request.ledger_text.splitlines() if r.strip()]
        rows = raw_rows + queued_rows
        results = SHARED_WORK_LEDGER_FOLD_MEMO.fold_rows(
            [(f"row{n}", raw) for n, raw in enumerate(rows)]
        )
        state: dict[str, dict[str, object]] = {}
        links: list[ModelWorkLedgerLink] = []
        opened: list[tuple[str, str, str, bool, str]] = []
        folded = 0
        authority_text: list[str] = []
        for n, (raw, result) in enumerate(zip(rows, results, strict=True)):
            if result is None:
                continue
            folded += 1
            apply_ops(state, result.ops)
            links.extend(result.links)
            if result.row.row_type in ("RULING", "OPERATOR-CONSENT"):
                authority_text.append(raw)
            stamp = result.row.row_ts.strftime(STAMP_FMT)
            for op in result.ops:
                if op.op is EnumWorkLedgerStateOp.OPEN:
                    opened.append(
                        (op.entity_key, op.kind.value, stamp, n >= len(raw_rows), raw)
                    )
        closure, _unresolved = close_relationships(state, links, as_of=request.now)

        floor = request.now - timedelta(hours=request.window_floor_hours)
        start = (
            min(request.window_from, floor)
            if request.window_from is not None
            else floor
        )
        start_stamp = start.strftime(STAMP_FMT)
        lane_now = request.session_lane
        items: list[_Item] = []
        for key, kind, stamp, queued, raw in opened:
            entity = closure.get(key)
            if entity is None or not entity["is_open"]:
                continue
            cells = _cells(raw)
            lane = _cell(cells, "lane") or _cell(cells, "from")
            ticket = _cell(cells, "ticket")
            text = cells[-1] if len(cells) > 2 else ""
            if kind == EnumWorkLedgerEntityKind.HOLD.value:
                items.append(
                    _Item(
                        "hold",
                        stamp,
                        "",
                        lane,
                        ticket,
                        _quote(text, stamp),
                        queued=queued,
                    )
                )
            elif kind in (
                EnumWorkLedgerEntityKind.RULING.value,
                EnumWorkLedgerEntityKind.CONSENT.value,
            ):
                if stamp < start_stamp:
                    continue
                quote = next((c for c in cells[2:] if c.startswith('"')), text).strip(
                    '"'
                )
                note = ""
                for relation, label in (
                    ("amended_by", "amended"),
                    ("corrected_by", "corrected"),
                ):
                    if entity.get(relation):
                        note += f" ({label} by {len(entity[relation])} row(s))"  # type: ignore[arg-type]
                amends = _cell(cells, "amends")
                if amends:
                    note += f" (amends {amends})"
                items.append(
                    _Item(
                        "ruling"
                        if kind == EnumWorkLedgerEntityKind.RULING.value
                        else "consent",
                        stamp,
                        "",
                        lane,
                        ticket,
                        _quote(quote + note, stamp),
                        queued=queued,
                    )
                )
            elif kind == EnumWorkLedgerEntityKind.MSG.value:
                to_cell = _cell(cells, "to")
                question = _cell(cells, "question")
                if question and "operator" in to_cell.split(","):
                    items.append(
                        _Item(
                            "open_question",
                            stamp,
                            "",
                            lane,
                            ticket,
                            _quote(question, stamp),
                            queued=queued,
                        )
                    )
                elif lane == lane_now and to_cell == lane_now:
                    due = _cell(cells, "due")
                    if due:
                        status = (
                            "overdue"
                            if due <= request.now.strftime(STAMP_FMT)
                            else "pending"
                        )
                        cond = f"due={due}"
                    else:
                        condition = (
                            _cell(cells, "after") and f"after={_cell(cells, 'after')}"
                        )
                        condition = condition or (
                            _cell(cells, "until") and f"until={_cell(cells, 'until')}"
                        )
                        if not condition:
                            continue
                        status, cond = "conditional", str(condition)
                    items.append(
                        _Item(
                            "overdue_promise",
                            stamp,
                            status,
                            lane,
                            ticket,
                            _quote(f"{cond} {text}", stamp),
                            queued=queued,
                        )
                    )
            elif kind == EnumWorkLedgerEntityKind.CLAIM.value:
                dead = request.live_lanes is not None and lane not in request.live_lanes
                items.append(
                    _Item(
                        "dead_lane" if dead else "open_claim",
                        stamp,
                        "dead" if dead else "",
                        lane,
                        ticket,
                        _quote(_cell(cells, "scope") or text, stamp),
                        queued=queued,
                    )
                )
        for cap in request.captures:
            if cap.said_at < start_stamp:
                continue
            if any(cap.prompt_id in text for text in authority_text):
                continue
            items.append(_capture_item(cap))
        return items, folded, rows

    def _block(
        self, request: ModelSessionRecoveryRequest
    ) -> ModelSessionRecoveryResult:
        items, folded, _rows = self._items(request)
        order = {kind: n for n, kind in enumerate(PRIORITY)}
        items.sort(key=lambda i: (order[i.kind], i.stamp, i.prompt_id))
        counts = Counter(i.kind for i in items)
        as_of = request.now.strftime(STAMP_FMT)
        ids = [
            c.prompt_id
            for c in sorted(request.captures, key=lambda c: (c.said_at, c.prompt_id))
        ]
        reviewed = f"{ids[0]}..{ids[-1]}" if ids else "none"
        trailer = f"[recovery-trailer] reviewed={reviewed} rows={folded} as_of={as_of}"
        header = (
            f"[recovery] as_of={as_of} lane={request.session_lane} "
            + " ".join(f"{k}={counts[k]}" for k in PRIORITY if counts[k])
        ).rstrip()

        mandatory = [i for i in items if i.kind not in DISCRETIONARY]
        discretionary = [i for i in items if i.kind in DISCRETIONARY]
        full = [_line(i) for i in mandatory]
        degraded = False
        if tokens("\n".join(full)) > request.render_ceiling_tokens:
            full = [_short(i) for i in mandatory]
            degraded = True
        dropped: Counter[str] = Counter()

        footer_reserve = tokens(trailer) + tokens(header) + 400
        lines = list(zip(mandatory, full, strict=True))
        while (
            lines
            and sum(tokens(x) + 1 for _, x in lines) + footer_reserve
            > request.hard_limit_tokens
        ):
            # past the hard limit: the oldest mandatory item goes first
            oldest = min(
                range(len(lines)),
                key=lambda n: (lines[n][0].stamp, lines[n][0].prompt_id),
            )
            dropped[lines[oldest][0].kind] += 1
            del lines[oldest]
        used = sum(tokens(x) + 1 for _, x in lines) + tokens(header) + tokens(trailer)

        kept_discretionary: list[tuple[_Item, str]] = []
        for item in discretionary:
            text = _line(item)
            if (
                used + tokens(text) + 1 + 400 <= request.budget_tokens
                and used + tokens(text) <= request.hard_limit_tokens
            ):
                kept_discretionary.append((item, text))
                used += tokens(text) + 1
            else:
                dropped[item.kind] += 1

        body = [header]
        body.extend(x for _, x in lines)
        body.extend(x for _, x in kept_discretionary)
        for kind in PRIORITY:
            if dropped[kind]:
                verb = "more" if kind in DISCRETIONARY else "dropped"
                paged = " --page 1" if kind not in DISCRETIONARY else ""
                body.append(
                    f"{kind}: {dropped[kind]} {verb} (read: {READ_KIND} {kind}{paged})"
                )
        if degraded:
            body.append(
                f"mandatory items shown as stamp and first {DEGRADED_CHARS} chars; "
                f"read whole: {READ_ONE} <stamp>"
            )
        body.append(
            "read what is listed as dropped or cut by that command in your first turn."
        )
        body.append(trailer)
        return ModelSessionRecoveryResult(
            block_text="\n".join(body),
            trailer=trailer,
            counts_by_kind=dict(counts),
            dropped_by_kind=dict(dropped),
        )

    # ------------------------------------------------------------------ index

    def _index(
        self, request: ModelSessionRecoveryRequest
    ) -> ModelSessionRecoveryResult:
        rows = [r for r in request.ledger_text.splitlines() if r.strip()]
        entries: list[str] = []
        by_type: Counter[str] = Counter()
        by_ticket: Counter[str] = Counter()
        authority: list[str] = []
        for raw in rows:
            cells = _cells(raw)
            stamp = cells[0]
            row_type = cells[1] if len(cells) > 1 else "?"
            lane = _cell(cells, "lane") or _cell(cells, "from")
            ticket = _cell(cells, "ticket")
            text = (
                " ".join(cells[-1].split())[:INDEX_TEXT_CHARS] if len(cells) > 2 else ""
            )
            by_type[row_type] += 1
            if ticket:
                by_ticket[ticket] += 1
            if row_type in ("HOLD", "RULING", "OPERATOR-CONSENT"):
                authority.append(f"{stamp} {row_type}")
            entries.append(
                f"{stamp} {row_type} {lane} {ticket} {text}".replace("  ", " ")[
                    :INDEX_ENTRY_CAP
                ]
            )
        as_of = request.now.strftime(STAMP_FMT)
        trailer = f"[recovery-trailer] reviewed=none rows={len(rows)} as_of={as_of}"
        out = [f"[ledger-index] rows={len(rows)} as_of={as_of}", "by type:"]
        out.extend(
            f"  {t}: {n}"
            for t, n in sorted(by_type.items(), key=lambda x: (-x[1], x[0]))
        )
        out.append("by ticket (top 20):")
        out.extend(
            f"  {t}: {n}"
            for t, n in sorted(by_ticket.items(), key=lambda x: (-x[1], x[0]))[:20]
        )
        out.append("newest hold, ruling and consent rows:")
        out.extend(f"  {x}" for x in authority[-10:][::-1])
        out.append(f"lookup: {READ_ONE} <stamp> prints one row whole")
        out = out[: ROLLUP_LINE_CAP - 1]
        if not any(x.startswith("lookup:") for x in out):
            out[-1] = f"lookup: {READ_ONE} <stamp> prints one row whole"
        out.append(trailer)
        return ModelSessionRecoveryResult(
            block_text="\n".join(out),
            trailer=trailer,
            counts_by_kind=dict(by_type),
            index_entries=tuple(entries),
        )
