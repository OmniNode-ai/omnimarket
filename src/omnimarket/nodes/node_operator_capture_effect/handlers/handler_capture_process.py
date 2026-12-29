# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCaptureProcess: turn each inboxed operator prompt into ledger rows (OMN-20905).

One run takes the store's worker lock (a second concurrent run returns at once), then, oldest
first, for each prompt in the inbox:

1. machine injections are recorded locally and removed, with no model call and no row;
2. the delegated local model classifies the message; when it cannot answer, or answers in a
   shape the compute node refuses, the deterministic fallback classifies it instead, so the
   prompt is never lost to a model outage;
3. every decision or preference is checked against the earlier rulings for drift;
4. the rows are appended through the ledger's own append command, in as few calls as one append
   request's size limit allows;
5. with a promotion lane, the words also become one RULING, OPERATOR-CONSENT or orchestrator
   inbox MSG (node_operator_capture_compute's promote_operator_words, joined to the session's
   assistant reply before the prompt), planned and appended with the capture rows (OMN-19513);
6. only when every row is appended is the prompt removed from the inbox and its record written
   to ``captures.jsonl``, a projection derived from the ledger rows. Every prompt, chat
   included, first gets raw rows (``kind=raw``, ``part=n/m`` over the row cap). A failed append
   or one that raises, is counted; after ``dead_letter_after_attempts`` the record moves to
   ``dead-letter/`` with a FRICTION row. A failed append leaves the prompt in the inbox for the next run, which
   is the session-start digest's pending count until it clears. A prompt that raises stays in the
   inbox and the run goes on to the next one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from annotated_types import MaxLen

from omnimarket.models.operator_capture import (
    EnumUtteranceKind,
    ModelCaptureProcessRequest,
    ModelCaptureProcessResult,
    ModelCaptureRowsRequest,
    ModelRulingDrift,
    ModelRulingDriftRequest,
    ModelUtterance,
    ModelUtteranceClassification,
    ModelUtteranceClassifyRequest,
    ModelWordsPromotionRequest,
)
from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_capture_rows import (
    STAMP_FORMAT,
    HandlerCaptureRows,
)
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_ruling_drift import (
    HandlerRulingDrift,
    prior_rulings_from_rows,
)
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_utterance_classify import (
    RESPONSE_CONTRACT,
    HandlerUtteranceClassify,
    build_classify_prompt,
    is_machine_injection,
)
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_words_promotion import (
    HandlerWordsPromotion,
)
from omnimarket.nodes.node_operator_capture_effect.handlers import capture_store
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    DelegateAnswer,
    DelegateRunner,
    LedgerAppender,
    onex_delegate_runner,
    onex_ledger_appender,
    stamp_request_cells,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.ledger_read import (
    Reader,
    prior_rows,
)

_DRIFT_KINDS = frozenset({EnumUtteranceKind.DECISION, EnumUtteranceKind.PREFERENCE})


@dataclass(frozen=True)
class _Outcome:
    """What one inboxed item added to the run's counts."""

    taken: int = 0
    processed: int = 0
    rows_appended: int = 0
    machine: int = 0
    errors: tuple[str, ...] = ()


# The cell a row gains when its quoted words were cut to fit one append; the raw rows of the
# same capture hold the whole words.
_CUT_CELL = "truncated=yes"
_CUT_END = ' ..."'
# What one append request takes, read from the request model that refuses more.
_ROWS_MAX = next(
    bound.max_length
    for bound in ModelWorkLedgerAppendRequest.model_fields["rows"].metadata
    if isinstance(bound, MaxLen)
)


def _stamped_size(row: str) -> int:
    """The row's size once stamped, in bytes: never under its length in characters."""
    return len(stamp_request_cells(row, str(uuid5(NAMESPACE_URL, ""))).encode("utf-8"))


def fit_row(row: str) -> str:
    """A row too long for one append keeps the start of its quoted words and says so.

    A consent row is never cut: its scope lists are its authority. A row left too long is
    refused by the append, which counts as a failed attempt.
    """
    over = _stamped_size(row) - _ROWS_MAX
    if over <= 0:
        return row
    cells = row.split(" | ")
    words = cells[-1].encode("utf-8")
    if cells[1:2] == ["OPERATOR-CONSENT"] or not words.endswith(b'"'):
        return row
    room = len(words) - over - len(f" | {_CUT_CELL}") - len(_CUT_END)
    if room <= words.find(b'"'):
        return row
    head = words[:room].decode("utf-8", "ignore")
    return " | ".join([*cells[:-1], _CUT_CELL, head + _CUT_END])


def append_batches(rows: Sequence[str]) -> list[list[str]]:
    """The rows in order, grouped into as few appends as one append request takes."""
    batches: list[list[str]] = []
    used = 0
    for row in map(fit_row, rows):
        size = _stamped_size(row)
        if batches and used + 1 + size <= _ROWS_MAX:
            batches[-1].append(row)
            used += 1 + size
        else:
            batches.append([row])
            used = size
    return batches


def capture_id_for(record: dict[str, Any]) -> str:
    key = f"{record.get('session_id')}\0{record.get('digest')}\0{record.get('received_at')}"
    return hashlib.sha256(key.encode()).hexdigest()[:16]


class HandlerCaptureProcess:
    """Process the inbox; injected ports keep the handler testable without a model or ledger."""

    def __init__(
        self,
        delegate: DelegateRunner | None = None,
        append: LedgerAppender | None = None,
        now: datetime | None = None,
        reader: Reader = None,
    ) -> None:
        self._delegate = delegate or onex_delegate_runner(None)
        self._append = append or onex_ledger_appender()
        self._now, self._reader = now, reader

    def handle(self, request: ModelCaptureProcessRequest) -> ModelCaptureProcessResult:
        root = request.store_dir
        with capture_store.worker_lock(root) as held:
            if not held:
                return ModelCaptureProcessResult(
                    pending=len(capture_store.pending(root)),
                    errors=("another capture worker holds the lock",),
                )
            return self._run(request)

    def _run(self, request: ModelCaptureProcessRequest) -> ModelCaptureProcessResult:
        root = request.store_dir
        processed = rows_appended = machine = taken = 0
        errors: list[str] = []
        prior_cache: list[tuple[str, ...] | None] = []
        for path in capture_store.pending(root):
            if taken >= request.max_captures:
                break
            try:
                outcome = self._take(request, path, prior_cache)
            except Exception as exc:
                # The item stays in the inbox and the next one runs. The type only: an exception's own text can carry the prompt's words.
                errors.append(f"{path.name}: {type(exc).__name__}")
                continue
            # An item that raised or cannot be read takes no place in the run's budget.
            taken += outcome.taken
            processed += outcome.processed
            rows_appended += outcome.rows_appended
            machine += outcome.machine
            errors.extend(outcome.errors)
        return ModelCaptureProcessResult(
            processed=processed,
            rows_appended=rows_appended,
            machine=machine,
            pending=len(capture_store.pending(root)),
            errors=tuple(errors),
        )

    def _append_counted(self, payload: str) -> tuple[bool, str]:
        """The ledger port, with a raised error answered as a failed append."""
        try:
            return self._append(payload)
        except Exception as exc:
            # Counted as an attempt by the caller.
            return False, f"ledger append raised {type(exc).__name__}"

    def _take(
        self,
        request: ModelCaptureProcessRequest,
        path: Path,
        prior_cache: list[tuple[str, ...] | None],
    ) -> _Outcome:
        """Append the rows of one inboxed prompt, or count the failed attempt."""
        root = request.store_dir
        try:
            record = capture_store.read_pending(path)
        except (OSError, ValueError) as exc:
            return _Outcome(errors=(f"{path.name}: unreadable ({exc})",))
        text = str(record.get("text", ""))
        utterance = ModelUtterance(
            capture_id=capture_id_for(record),
            text=text,
            session_id=str(record.get("session_id") or "unknown"),
            source=str(record.get("source") or "unknown"),
            captured_at=datetime.fromisoformat(str(record["received_at"])),
        )
        planned = record.get("rows_planned")
        if isinstance(planned, list):
            # A run that appended part of this prompt's rows planned them; the rest go out
            # as planned (restamped to now), never reclassified, so no row is written twice.
            stamp = (self._now or datetime.now(UTC)).strftime(STAMP_FORMAT)
            rows = tuple(capture_store.restamp(str(r), stamp) for r in planned)
            classification = None
        elif is_machine_injection(text):
            capture_store.record_machine(
                root,
                {**record, "capture_id": utterance.capture_id, "status": "machine"},
            )
            path.unlink(missing_ok=True)
            return _Outcome(taken=1, processed=1, machine=1)
        else:
            classification, rows = self._classify(
                request, utterance, prior_cache, str(record.get("prompt_id") or "")
            )
        remaining = list(rows)
        landed = [str(r) for r in record.get("rows_landed", [])]
        if not isinstance(planned, list):
            # Plan before the first append, so a crash after it resumes from the plan and
            # never reclassifies a prompt that already has rows in the ledger.
            record["rows_planned"] = remaining[:]
            record.setdefault(
                "classification",
                capture_store.classification_summary(classification),
            )
            capture_store.rewrite_pending(path, record)
        appended = 0
        # OMN-20275: a prompt's rows go in as few appends as one request takes, so one receipt
        # answers for as many as possible; sent one at a time a multi-row ruling overran the
        # append budget and left some rows without their companions.
        for batch in append_batches(remaining):
            ok, detail = self._append_counted("\n".join(batch))
            if not ok:
                break
            appended += len(batch)
            landed += batch
            remaining = remaining[len(batch) :]
            record["rows_planned"] = remaining[:]
            record["rows_landed"] = landed
            capture_store.rewrite_pending(path, record)
        if remaining:
            errors = [f"{path.name}: {detail}"]
            record["rows_planned"] = remaining
            record["attempts"] = int(record.get("attempts", 0)) + 1
            record.setdefault(
                "classification",
                capture_store.classification_summary(classification),
            )
            if record["attempts"] >= request.dead_letter_after_attempts:
                errors.append(
                    capture_store.dead_letter(
                        root,
                        path,
                        record,
                        capture_id=utterance.capture_id,
                        now=self._now or datetime.now(UTC),
                        friction_existing=request.friction_existing,
                        append=self._append_counted,
                    )
                )
            else:
                capture_store.rewrite_pending(path, record)
            return _Outcome(taken=1, rows_appended=appended, errors=tuple(errors))
        capture_store.record_capture(root, tuple(landed))
        path.unlink(missing_ok=True)
        return _Outcome(taken=1, processed=1, rows_appended=appended)

    def _classify(
        self,
        request: ModelCaptureProcessRequest,
        utterance: ModelUtterance,
        prior_cache: list[tuple[str, ...] | None],
        prompt_id: str,
    ) -> tuple[ModelUtteranceClassification, tuple[str, ...]]:
        answer = (
            self._delegate(build_classify_prompt(utterance.text), RESPONSE_CONTRACT)
            if request.delegate
            else DelegateAnswer(None, None, "delegation off for this run")
        )
        classification = HandlerUtteranceClassify().handle(
            ModelUtteranceClassifyRequest(
                utterance=utterance,
                delegated_response=answer.response,
                delegated_model=answer.model,
                delegated_error=answer.error,
            )
        )
        drift: dict[str, ModelRulingDrift] = {}
        if any(i.kind in _DRIFT_KINDS for i in classification.items):
            if not prior_cache:
                prior_cache.append(prior_rows(request.ledger_path, self._reader))
            prior = prior_rulings_from_rows(prior_cache[0])
            for item in classification.items:
                if item.kind in _DRIFT_KINDS:
                    drift[item.item_id] = HandlerRulingDrift().handle(
                        ModelRulingDriftRequest(
                            item=item, prior=prior, said_at=utterance.captured_at
                        )
                    )
        stamp = self._now or datetime.now(UTC)
        raw = capture_store.raw_rows(request, utterance, prompt_id, stamp)
        classified = (
            HandlerCaptureRows()
            .handle(
                ModelCaptureRowsRequest(
                    utterance=utterance,
                    classification=classification,
                    drift=drift,
                    stamp=stamp,
                )
            )
            .rows
        )
        rows = raw + classified
        if request.promotion_lane and classified:
            # The operator's words also become a RULING, an OPERATOR-CONSENT or an inbox MSG
            # to the orchestrator, planned with the capture rows so a crash writes none twice.
            promotion = HandlerWordsPromotion().handle(
                ModelWordsPromotionRequest(
                    utterance=utterance,
                    classification=classification,
                    drift=drift,
                    reply=capture_store.reply_before(
                        request.store_dir,
                        session_id=utterance.session_id,
                        at=utterance.captured_at,
                    ),
                    lane=request.promotion_lane,
                    stamp=stamp,
                )
            )
            rows += promotion.rows
        return classification, rows


__all__ = ["HandlerCaptureProcess", "append_batches", "capture_id_for", "fit_row"]
