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
4. the rows are appended through the ledger's own append command, all of a prompt's rows in one
   call when they fit one append; else a row too long becomes numbered parts and the rows go in
   as few calls as hold them;
5. with a promotion lane, the words also become one RULING, OPERATOR-CONSENT or orchestrator
   inbox MSG (node_operator_capture_compute's promote_operator_words, joined to the session's
   assistant reply before the prompt), planned and appended with the capture rows (OMN-19513);
6. only when every row is appended is the prompt removed from the inbox and its record written
   to ``captures.jsonl``, a projection derived from the ledger rows. Every prompt, chat
   included, first gets raw rows (``kind=raw``, ``part=n/m`` over the row cap). A failed append,
   or anything else a prompt raises, is counted and the run goes on to the next prompt; after ``dead_letter_after_attempts`` the record moves to ``dead-letter/`` with a
   FRICTION row. A failed append leaves the prompt in the inbox for the next run, which
   is the session-start digest's pending count until it clears.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from annotated_types import MaxLen

from omnimarket.models.operator_capture import (
    EnumUtteranceKind,
    ModelAppendBatchesRequest,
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
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_append_batches import (
    HandlerAppendBatches,
)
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
# The append request declares the most one append carries, in characters; bytes are never fewer.
_APPEND_MAX_BYTES = next(
    limit.max_length
    for limit in ModelWorkLedgerAppendRequest.model_fields["rows"].metadata
    if isinstance(limit, MaxLen)
)
# A row of the grammar, to measure the request cells an append adds to every row.
_PROBE_ROW = "2000-01-01T00:00:00Z | STATUS | lane=probe"
_ROW_OVERHEAD_BYTES = (
    len(stamp_request_cells(_PROBE_ROW, str(UUID(int=0)))) - len(_PROBE_ROW) + 1
)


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
        processed = rows_appended = machine = 0
        errors: list[str] = []
        prior_cache: list[tuple[str, ...] | None] = []
        for path in capture_store.pending(root)[: request.max_captures]:
            try:
                record = capture_store.read_pending(path)
            except (OSError, ValueError) as exc:
                errors.append(f"{path.name}: unreadable ({exc})")
                continue
            done_before = len(record.get("rows_done", []))
            try:
                if self._is_machine(record):
                    capture_store.record_machine(
                        root,
                        {
                            **record,
                            "capture_id": capture_id_for(record),
                            "status": "machine",
                        },
                    )
                    path.unlink(missing_ok=True)
                    machine += 1
                    processed += 1
                    continue
                failure = self._append_prompt(request, path, record, prior_cache)
            except Exception as exc:
                # One bad prompt never stops the next. Only the type: the message of a
                # validation error repeats the operator's words.
                failure = type(exc).__name__
            rows_appended += len(record.get("rows_done", [])) - done_before
            if failure is None:
                processed += 1
                continue
            errors.append(f"{path.name}: {failure}")
            record["attempts"] = int(record.get("attempts", 0)) + 1
            if record["attempts"] >= request.dead_letter_after_attempts:
                errors.append(
                    capture_store.dead_letter(
                        root,
                        path,
                        record,
                        capture_id=capture_id_for(record),
                        now=self._now or datetime.now(UTC),
                        friction_existing=request.friction_existing,
                        append=self._try_append,
                    )
                )
            else:
                capture_store.rewrite_pending(path, record)
        return ModelCaptureProcessResult(
            processed=processed,
            rows_appended=rows_appended,
            machine=machine,
            pending=len(capture_store.pending(root)),
            errors=tuple(errors),
        )

    @staticmethod
    def _is_machine(record: dict[str, Any]) -> bool:
        planned = record.get("rows_planned")
        return not isinstance(planned, list) and is_machine_injection(
            str(record.get("text", ""))
        )

    def _append_prompt(
        self,
        request: ModelCaptureProcessRequest,
        path: Path,
        record: dict[str, Any],
        prior_cache: list[tuple[str, ...] | None],
    ) -> str | None:
        """Plan and append one prompt's rows; the refusal's text when an append is refused."""
        planned = record.get("rows_planned")
        if isinstance(planned, list):
            # A run that appended part of this prompt's rows planned them; the rest go out
            # as planned (restamped to now), never reclassified, so no row is written twice.
            stamp = (self._now or datetime.now(UTC)).strftime(STAMP_FORMAT)
            rows = tuple(capture_store.restamp(str(r), stamp) for r in planned)
        else:
            utterance = ModelUtterance(
                capture_id=capture_id_for(record),
                text=str(record.get("text", "")),
                session_id=str(record.get("session_id") or "unknown"),
                source=str(record.get("source") or "unknown"),
                captured_at=datetime.fromisoformat(str(record["received_at"])),
            )
            classification, rows = self._classify(
                request, utterance, prior_cache, str(record.get("prompt_id") or "")
            )
            record.setdefault(
                "classification",
                capture_store.classification_summary(classification),
            )
        batches = (
            HandlerAppendBatches()
            .handle(
                ModelAppendBatchesRequest(
                    rows=rows,
                    max_bytes=_APPEND_MAX_BYTES,
                    row_overhead_bytes=_ROW_OVERHEAD_BYTES,
                )
            )
            .batches
        )
        remaining = [row for batch in batches for row in batch]
        # Plan before the first append, so a crash after it resumes from the plan and
        # never reclassifies a prompt that already has rows in the ledger.
        record["rows_planned"] = remaining
        capture_store.rewrite_pending(path, record)
        done: list[str] = list(record.get("rows_done", []))
        # OMN-20275: a prompt's rows go as ONE append where they fit, so one request carries
        # them and one receipt answers for them.
        for batch in batches:
            ok, detail = self._try_append("\n".join(batch))
            if not ok:
                return detail
            done += batch
            remaining = remaining[len(batch) :]
            record["rows_done"] = done
            record["rows_planned"] = remaining
            capture_store.rewrite_pending(path, record)
        capture_store.record_capture(request.store_dir, tuple(done))
        path.unlink(missing_ok=True)
        return None

    def _try_append(self, rows: str) -> tuple[bool, str]:
        """One append; anything it raises is a refused append, named by its type alone."""
        try:
            return self._append(rows)
        except Exception as exc:
            return False, type(exc).__name__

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


__all__ = ["HandlerCaptureProcess", "capture_id_for"]
