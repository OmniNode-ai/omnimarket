# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure quote-recall measurement of one compaction's restored context (OMN-27492).

A quote is a span in straight or curly double quotes of 20 or more characters and
4 or more words, normalized (lower case, whitespace collapsed, quotes
straightened): the rule of the native-compaction survival baseline, so the two
shares compare. A candidate is a quote from a RULING, CORRECTION or
OPERATOR-CONSENT row stamped inside the candidate window before the compaction,
and present in the context the compaction replaced: the precompact item plus the
previous restore's injected text. The share is the candidates found in the
compact item plus this restore's injected text.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta

from pydantic import JsonValue

from omnimarket.nodes.node_compaction_loss_compute.models.model_compaction_restore import (
    EnumRestoreStatus,
    ModelCompactionRestoreMeasured,
    ModelCompactionRestoreRequest,
)

__all__ = ["HandlerCompactionRestore"]

_QUOTED = re.compile(r'"([^"]*)"|\u201c([^\u201d]*)\u201d')
_STRAIGHTEN = str.maketrans(
    {"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"}
)
_RULED_ROWS = frozenset({"RULING", "CORRECTION", "OPERATOR-CONSENT"})
_MIN_CHARS = 20
_MIN_WORDS = 4


def _normalize(text: str) -> str:
    return " ".join(text.translate(_STRAIGHTEN).lower().split())


def _quotes(text: str) -> Iterator[str]:
    for match in _QUOTED.finditer(text):
        span = match.group(1) if match.group(1) is not None else match.group(2)
        normalized = _normalize(span)
        if len(span) >= _MIN_CHARS and len(normalized.split()) >= _MIN_WORDS:
            yield normalized


def _strings(value: JsonValue) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _haystack(records: tuple[dict[str, JsonValue], ...], *extra: str) -> str:
    # Each string is normalized on its own and joined by a newline, which no
    # normalized quote holds, so a quote never matches across two strings.
    parts = [text for record in records for text in _strings(record)]
    return "\n".join(_normalize(part) for part in (*parts, *extra))


class HandlerCompactionRestore:
    """Score what share of the candidate quotes came back after one compaction."""

    def handle(
        self, request: ModelCompactionRestoreRequest
    ) -> ModelCompactionRestoreMeasured:
        def measured(
            status: EnumRestoreStatus,
            reading: str,
            total: int | None = None,
            found: int | None = None,
            native: int | None = None,
        ) -> ModelCompactionRestoreMeasured:
            return ModelCompactionRestoreMeasured(
                session_id=request.session_id,
                compaction_id=request.compaction_id,
                compacted_at=request.compacted_at,
                status=status,
                reading=reading,
                candidate_window_days=request.overlay.candidate_window_days,
                candidates_total=total,
                candidates_found=found,
                share=found / total if total and found is not None else None,
                native_share=native / total if total and native is not None else None,
                baseline_share=request.overlay.baseline_survival_share,
            )

        precompact = request.precompact_records
        compact = request.compact_records
        restored = request.restored
        lagging = (
            request.ledger_read_through is None
            or request.ledger_read_through < request.compacted_at
        )
        if lagging or precompact is None or compact is None or restored is None:
            missing = [
                reason
                for absent, reason in (
                    (lagging, "ledger projection lagging"),
                    (precompact is None, "precompact item missing"),
                    (compact is None, "compact item missing"),
                    (restored is None, "restore event missing"),
                )
                if absent
            ]
            return measured(
                EnumRestoreStatus.INCOMPLETE, f"INCOMPLETE: {'; '.join(missing)}"
            )

        previous = request.previous_restore_injected_text
        window = _haystack(precompact, *([previous] if previous else []))
        earliest = request.compacted_at - timedelta(
            days=request.overlay.candidate_window_days
        )
        candidates = {
            quote
            for row in request.ledger_rows
            if row.row_type in _RULED_ROWS
            and earliest <= row.stamped_at < request.compacted_at
            for quote in _quotes(row.text)
            if quote in window
        }
        if not candidates:
            return measured(EnumRestoreStatus.NO_CANDIDATES, "no candidates", 0, 0, 0)

        context = _haystack(compact, restored.injected_text)
        summary = _haystack(compact)
        found = sum(1 for quote in candidates if quote in context)
        return measured(
            EnumRestoreStatus.MEASURED,
            f"{found} of {len(candidates)} candidate quotes restored",
            len(candidates),
            found,
            sum(1 for quote in candidates if quote in summary),
        )
