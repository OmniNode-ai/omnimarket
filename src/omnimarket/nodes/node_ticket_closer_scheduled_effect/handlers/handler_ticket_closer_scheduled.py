# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket closer on the runtime's schedule (OMN-24138).

handle takes the runtime tick. A tick inside the overlay's interval returns nothing and does not move the
last-run time; the tick that is due reads the candidate tickets through the source the overlay names, runs the
DoD verifier against the overlay's execution audience, decides each candidate with the flip predicate the
closeout sweep already owns (including its runtime-proof conjunct) and moves the ones that pass to the
overlay's done state through the ticket write node. A verifier that cannot run judges nothing: its ticket is
reported and nothing is written. Nothing here names a cadence, a path or a host.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.handlers.runtime_dispatch_budget import RUNTIME_DISPATCH_BUDGET_SECONDS
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.handlers.ticket.closer_verification import (
    subject_refusal,
)
from omnimarket.models.dod_closeout_sweep import (
    EnumCloseoutAction,
    EnumCloseoutDecisionKind,
    ModelDodCloseoutDecisionRequest,
)
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelProofCloseRequest,
    ModelRuntimeReceipt,
)
from omnimarket.models.ticket_closer import (
    EnumCloserAction,
    EnumCloserReadingSource,
    ModelCloserCandidate,
    ModelCloserTicketOutcome,
    ModelCloserVerifyReading,
    ModelCloserWriteReceipt,
    ModelTicketCloserResult,
    ModelTicketCloserScheduleOverlay,
    closer_status_line,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    flip_decision,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import dispatch_budget
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.bound_profile import (
    BoundProfileRefusedError,
    CloserParts,
    bound_closer_parts,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.closer_protocols import (
    ProtocolCloserCandidateSource,
    ProtocolCloserVerifier,
    ProtocolTicketDoneWriter,
)

SCHEDULE_OVERLAY_ID = "node_ticket_closer_scheduled_effect"
SCHEDULE_OVERLAY_FILE_ENV = "ONEX_TICKET_CLOSER_SCHEDULE_OVERLAY"
_LOG = logging.getLogger(__name__)


class UnreadCloserCandidates:
    """The in-memory default profile: the source could not read, so no candidate is drawn."""

    def candidates(
        self, now: datetime, limit: int
    ) -> list[ModelCloserCandidate] | None:
        return None


class UnboundCloserVerifier:
    """The in-memory default verifier: nothing is bound, so a verify cannot run."""

    def verify(
        self, ticket_id: str, execution_audience: str
    ) -> ModelCloserVerifyReading:
        return ModelCloserVerifyReading(
            ticket_id=ticket_id,
            ran=False,
            error_code="VERIFIER_NOT_BOUND",
        )


class RefusingDoneWriter:
    """The in-memory default writer: nothing is bound, so a move to done refuses."""

    def mark_done(
        self, ticket_id: str, *, state: str, lane: str, evidence: str
    ) -> ModelCloserWriteReceipt:
        return ModelCloserWriteReceipt(ok=False, reason="writer not bound")


class HandlerTicketCloserScheduled:
    """Gate on the schedule, examine the candidates, flip the ones the predicate passes, return the result."""

    def __init__(
        self,
        *,
        schedule: ModelTicketCloserScheduleOverlay | None = None,
        source: ProtocolCloserCandidateSource | None = None,
        verifier: ProtocolCloserVerifier | None = None,
        writer: ProtocolTicketDoneWriter | None = None,
        environ: Mapping[str, str] | None = None,
        run_budget_seconds: float = RUNTIME_DISPATCH_BUDGET_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._schedule = schedule
        self._run_budget = run_budget_seconds
        self._monotonic = monotonic
        self._source: ProtocolCloserCandidateSource = source or UnreadCloserCandidates()
        self._verifier: ProtocolCloserVerifier = verifier or UnboundCloserVerifier()
        self._writer: ProtocolTicketDoneWriter = writer or RefusingDoneWriter()
        self._injected = (
            source is not None or verifier is not None or writer is not None
        )
        self._bound: CloserParts | None = None
        self._environ = environ
        self._last_run: datetime | None = None
        # The cursor (OMN-25487): tickets that have had a turn in this pass over the candidate list. A tick that stops at
        # its budget leaves the rest unstarted, and the next tick puts them first instead of re-reading the head.
        self._turn_taken: set[str] = set()
        self._running = False
        self._refusals = ScheduledOverlayRefusalLatch(SCHEDULE_OVERLAY_ID)

    def _env(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    def _schedule_overlay(self) -> ModelTicketCloserScheduleOverlay:
        if self._schedule is None:
            self._schedule = load_structured_overlay(
                SCHEDULE_OVERLAY_ID,
                ModelTicketCloserScheduleOverlay,
                self._env(),
                file_env=SCHEDULE_OVERLAY_FILE_ENV,
            )
        return self._schedule

    def _runtime_proof(
        self, candidate: ModelCloserCandidate, reading: ModelCloserVerifyReading
    ) -> ModelProofCloseRequest | None:
        # A clean passing verifier is itself one runtime receipt for the proof's conjunct; a
        # verifier that did not run, failed a check or read no revision adds nothing.
        proof = candidate.runtime_proof
        if (
            proof is not None
            and reading.error_code == ""
            and reading.failed_count == 0
            and reading.behavior_proving_count > 0
            and reading.head_revision
        ):
            receipt = ModelRuntimeReceipt(
                kind=EnumRuntimeReceiptKind.DOD_VERIFY_PASS,
                passed=True,
                revision=reading.head_revision,
                exercises_running_system=reading.exercises_running_system,
            )
            proof = proof.model_copy(update={"receipts": (*proof.receipts, receipt)})
        return proof

    def _from_cursor(
        self, candidates: list[ModelCloserCandidate]
    ) -> list[ModelCloserCandidate]:
        """The candidates that have not had a turn this pass first; a finished pass starts over."""
        waiting = [c for c in candidates if c.ticket_id not in self._turn_taken]
        if not waiting:
            self._turn_taken.clear()
            return list(candidates)
        taken = [c for c in candidates if c.ticket_id in self._turn_taken]
        return [*waiting, *taken]

    async def handle(self, request: ModelRuntimeTick) -> ModelTicketCloserResult | None:
        try:
            schedule = self._schedule_overlay()
        except NodeOverlayNotFoundError as exc:
            self._refusals.refuse(exc)
            return None
        now = request.now.astimezone(UTC)
        last = self._last_run
        if last is not None and (now - last) < timedelta(
            seconds=schedule.run_interval_seconds
        ):
            return None
        # A run waits on the ticket node for up to the overlay's timeout per call, and the runtime calls handle on its event
        # loop, so the run goes to a worker thread; a tick that arrives while one is in flight starts no second run.
        if self._running:
            return None
        self._running = True
        try:
            return await asyncio.to_thread(self._run, request, schedule, now)
        finally:
            self._running = False

    def _run(
        self,
        request: ModelRuntimeTick,
        schedule: ModelTicketCloserScheduleOverlay,
        now: datetime,
    ) -> ModelTicketCloserResult | None:
        started_at = self._monotonic()
        source, verifier, writer = self._source, self._verifier, self._writer
        if (
            not self._injected
            and schedule.reading_source is EnumCloserReadingSource.CONTRACT_CLONES
        ):
            try:
                if self._bound is None:
                    self._bound = bound_closer_parts(schedule, self._env())
            except BoundProfileRefusedError as exc:
                self._last_run = now
                unread_reason = f"bound profile refused: {exc}"
                result = ModelTicketCloserResult(
                    tick_id=str(request.tick_id),
                    computed_at=now,
                    candidates_read=False,
                    examined=0,
                    flipped=0,
                    outcomes=(),
                    unread_reason=unread_reason,
                    status_line=closer_status_line(
                        candidates_read=False,
                        outcomes=(),
                        unread_reason=unread_reason,
                    ),
                )
                _LOG.info("%s", result.status_line)
                return result
            source, verifier, writer = (
                self._bound.source,
                self._bound.verifier,
                self._bound.writer,
            )
        candidates = source.candidates(now, schedule.max_candidates_per_run)
        self._last_run = now
        self._refusals.recovered()
        unread_repositories = tuple(getattr(source, "unread_repositories", ()))
        failed_reads = getattr(source, "ticket_read_failed", 0)
        if failed_reads:
            _LOG.warning("ticket-closer ticket_read_failed=%s", failed_reads)
        if candidates is None:
            unread_reason = (
                "reading_source is unread: no candidate source is bound"
                if schedule.reading_source is EnumCloserReadingSource.UNREAD
                else str(getattr(source, "unread_cause", "") or "")
                or "the candidate source could not read its contracts, merges or pull requests"
            )
            result = ModelTicketCloserResult(
                tick_id=str(request.tick_id),
                computed_at=now,
                candidates_read=False,
                examined=0,
                flipped=0,
                outcomes=(),
                unread_reason=unread_reason,
                unread_repositories=unread_repositories,
                status_line=closer_status_line(
                    candidates_read=False,
                    outcomes=(),
                    unread_reason=unread_reason,
                    unread_repositories=unread_repositories,
                ),
            )
            _LOG.info("%s", result.status_line)
            return result
        outcomes: list[ModelCloserTicketOutcome] = []
        batch = self._from_cursor(candidates)[: schedule.max_candidates_per_run]
        deferred = 0
        # The runtime abandons a tick dispatch at its deadline, so two budgets end a run between candidates (OMN-26316):
        # the overlay's optional run_budget_seconds defers the rest once spent (the next run reads them again), and the
        # runtime dispatch budget starts no candidate whose worst case would end past it (read as not run this run).
        # Reserve every call the writer may need, including final readback. A verifier
        # without an explicit budget also needs one ticket timeout for its own read.
        ticket_timeout = float(schedule.ticket_timeout_seconds or 0)
        writer_seconds = ticket_timeout * getattr(writer, "dispatch_calls", 1)
        # Reserve one gateway wait. Each subsequent repository needs room for
        # its own wait without spending the comment, transition or readback budget.
        gate = self._bound.open_prs if self._bound is not None else None
        write_reserve = writer_seconds + (gate.read_timeout_s if gate else 0)
        recheck_deadline = started_at + self._run_budget - writer_seconds
        static_worst_case = ticket_timeout + write_reserve
        # A verify is a local process the bus timeout does not bound (OMN-25487): the slowest ticket measured this run is
        # also the cost assumed for the next one, so a slow verifier ends the tick early instead of past the deadline.
        slowest = 0.0
        previous_started: float | None = None
        # OMN-25856: a verifier that honours the dispatch budget (the DoD verifier does) never runs past the share it is
        # handed, so the slowest ticket measured is no estimate of the next one: each candidate gets a fair share of the
        # time left and a ticket whose checks were each killed at the per-check ceiling ends unresolved at its share
        # instead of making every ticket behind it read verify_not_run.
        bounded = bool(getattr(verifier, "honours_dispatch_budget", False))
        for index, candidate in enumerate(batch):
            now_mono = self._monotonic()
            if previous_started is not None:
                slowest = max(slowest, now_mono - previous_started)
                previous_started = None
            elapsed = now_mono - started_at
            worst_case = write_reserve if bounded else max(static_worst_case, slowest)
            share = (self._run_budget - elapsed - write_reserve) / (len(batch) - index)
            if (
                schedule.run_budget_seconds is not None
                and elapsed >= schedule.run_budget_seconds
            ):
                deferred = len(batch) - index
                _LOG.warning(
                    "ticket-closer run budget %ss spent, deferred=%s",
                    schedule.run_budget_seconds,
                    deferred,
                )
                break
            if (bounded and share < 1.0) or elapsed + worst_case > self._run_budget:
                outcomes.append(
                    ModelCloserTicketOutcome(
                        ticket_id=candidate.ticket_id,
                        action=EnumCloserAction.VERIFY_NOT_RUN,
                        reason=(
                            f"not started: {elapsed:.0f}s into the run, a verify and write of up to "
                            f"{worst_case}s would end past the {self._run_budget:g}s runtime dispatch budget"
                        ),
                    )
                )
                continue
            self._turn_taken.add(candidate.ticket_id)
            if (
                candidate.runtime_proof is not None
                and candidate.runtime_proof.ticket_id != candidate.ticket_id
            ):
                outcomes.append(
                    ModelCloserTicketOutcome(
                        ticket_id=candidate.ticket_id,
                        action=EnumCloserAction.HELD,
                        reason="runtime proof belongs to a different ticket",
                    )
                )
                continue
            previous_started = now_mono
            try:
                if bounded:
                    with dispatch_budget(share):
                        reading = verifier.verify(
                            candidate.ticket_id, schedule.execution_audience
                        )
                else:
                    reading = verifier.verify(
                        candidate.ticket_id, schedule.execution_audience
                    )
            except Exception as exc:
                outcomes.append(
                    ModelCloserTicketOutcome(
                        ticket_id=candidate.ticket_id,
                        action=EnumCloserAction.VERIFY_NOT_RUN,
                        reason=f"verifier raised {type(exc).__name__}",
                    )
                )
                continue
            if reading.ticket_id != candidate.ticket_id or not reading.ran:
                outcomes.append(
                    ModelCloserTicketOutcome(
                        ticket_id=candidate.ticket_id,
                        action=EnumCloserAction.VERIFY_NOT_RUN,
                        reason=(
                            "verifier reading belongs to a different ticket"
                            if reading.ticket_id != candidate.ticket_id
                            else f"{reading.error_code}: {reading.error_detail}".strip()
                        ),
                    )
                )
                continue
            if self._bound is not None:
                refusal = subject_refusal(candidate, reading, self._bound.repositories)
                if refusal:
                    outcomes.append(
                        ModelCloserTicketOutcome(
                            ticket_id=candidate.ticket_id,
                            action=EnumCloserAction.HELD,
                            reason=refusal,
                        )
                    )
                    continue
            proof = self._runtime_proof(candidate, reading)
            decision = flip_decision(
                request=ModelDodCloseoutDecisionRequest(
                    kind=EnumCloseoutDecisionKind.FLIP_DECISION,
                    date=now.date().isoformat(),
                    ticket_id=candidate.ticket_id,
                    total_checks=reading.total_checks,
                    verified_count=reading.verified_count,
                    failed_count=reading.failed_count,
                    non_probative_count=reading.non_probative_count,
                    behavior_proving_count=reading.behavior_proving_count,
                    criteria=list(candidate.criteria),
                    bound_criteria=list(reading.bound_criteria),
                    prior_reversal=candidate.prior_reversal,
                    outcome_changed_since_reversal=candidate.outcome_changed_since_reversal,
                    all_prs_merged=candidate.all_prs_merged,
                    runtime_proof=proof,
                )
            )
            if decision.action is EnumCloseoutAction.FLIPPED_DONE:
                if gate is not None:
                    hold = gate.hold_before_done(
                        candidate.ticket_id,
                        lambda: recheck_deadline - self._monotonic(),
                    )
                    if hold is not None:
                        outcomes.append(
                            ModelCloserTicketOutcome(
                                ticket_id=candidate.ticket_id,
                                action=EnumCloserAction.HELD,
                                reason=hold,
                            )
                        )
                        continue
                try:
                    receipt = writer.mark_done(
                        candidate.ticket_id,
                        state=schedule.done_state,
                        lane=schedule.lane,
                        evidence=(
                            f"dod_verify total={reading.total_checks} "
                            f"verified={reading.verified_count} "
                            f"behavior_proving={reading.behavior_proving_count} "
                            f"revision={reading.head_revision}"
                        ),
                    )
                except Exception as exc:
                    outcomes.append(
                        ModelCloserTicketOutcome(
                            ticket_id=candidate.ticket_id,
                            action=EnumCloserAction.WRITE_REFUSED,
                            reason=f"writer raised {type(exc).__name__}",
                        )
                    )
                    continue
                if receipt.ok:
                    outcomes.append(
                        ModelCloserTicketOutcome(
                            ticket_id=candidate.ticket_id,
                            action=EnumCloserAction.FLIPPED_DONE,
                        )
                    )
                else:
                    outcomes.append(
                        ModelCloserTicketOutcome(
                            ticket_id=candidate.ticket_id,
                            action=EnumCloserAction.WRITE_REFUSED,
                            reason=receipt.reason,
                        )
                    )
            else:
                outcomes.append(
                    ModelCloserTicketOutcome(
                        ticket_id=candidate.ticket_id,
                        action=EnumCloserAction.HELD,
                        reason=decision.reason or decision.primary_blocker or "",
                        unmet=tuple(decision.unmet or ()),
                    )
                )
        result = ModelTicketCloserResult(
            tick_id=str(request.tick_id),
            computed_at=now,
            candidates_read=True,
            examined=len(outcomes),
            flipped=sum(
                1
                for outcome in outcomes
                if outcome.action is EnumCloserAction.FLIPPED_DONE
            ),
            outcomes=tuple(outcomes),
            deferred=deferred,
            unread_repositories=unread_repositories,
            status_line=closer_status_line(
                candidates_read=True,
                outcomes=outcomes,
                unread_reason="",
                deferred=deferred,
                unread_repositories=unread_repositories,
            ),
        )
        _LOG.info("%s", result.status_line)
        return result
