# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Landing tick orchestrator: one tick through the node path, compared per pull request (OMN-22921).

handle(ModelTickRequest) -> ModelTickResult. The decider computes the tick's decision from the
facts, the reducer node folds it per pull request and names each one that differs from the
decision the script recorded, and one event goes out on the contract's topic: compared, or a typed
failure. Replay and observe never write. Act is refused unless the overlay enables it, and then
only an injected writer is ever called; the script keeps landing until the node reads true too.

A landing snapshot step record carries no recorded decision. For a cutover repository the old
controller rules out of scope (it reads no facts and decides nothing for it), act mode writes that
record itself, no action, and compares that repository's subjects only; any other tick with no
recorded decision is refused RECORDED_DECISION_MISSING (OMN-23458). When the record instead
carries the old controller's finished tick (its decision rows, never its facts), the compare step
uses that controller's real decision for the tick, in scope, instead of a synthetic no action
(OMN-23665). An observe-mode record with neither is unread, CONTROLLER_TICK_MISSING: observe mode
never assumes a decision (OMN-22921).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Protocol

import yaml

from omnimarket.events.pr_landing_github.enum_pr_landing_github_mode import (
    EnumPrLandingGithubMode,
)
from omnimarket.handlers.emission_sink import ChainEmitter, ProtocolEmissionSink
from omnimarket.models.landing_controller_tick import (
    ModelComparedTick,
    ModelControllerTickAuditSpec,
    ModelControllerTickLedgerRequest,
    ModelControllerTickLedgerResult,
)
from omnimarket.models.landing_decision import (
    EnumLandingActionKind,
    EnumLivenessRead,
    ModelLandingAction,
    ModelLandingControllerState,
    ModelLandingDecision,
)
from omnimarket.models.landing_tick import (
    ModelTickReduceInput,
)
from omnimarket.models.pr_landing_rerun_request.enum_rerun_verdict import (
    EnumRerunVerdict,
)
from omnimarket.models.pr_landing_rerun_request.model_landing_rerun_answer import (
    ModelLandingRerunAnswer,
)
from omnimarket.models.pr_landing_rerun_request.model_rerun_decide_input import (
    ModelRerunDecideInput,
    ModelRerunGrant,
)
from omnimarket.models.scm import ModelScmTopics
from omnimarket.nodes.node_pr_landing_rerun_request_compute.handlers.handler_pr_landing_rerun_request import (
    HandlerPrLandingRerunRequest,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_ports import (
    InMemoryTickLedgerAppender,
    InMemoryTickPublisher,
    InMemoryTickWriter,
    NodePathDecider,
    ProtocolTickDecider,
    ProtocolTickLedgerAppender,
    ProtocolTickLivenessReader,
    ProtocolTickPublisher,
    ProtocolTickWriter,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_rerun_ledger import (
    InMemoryRerunLedger,
    ProtocolRerunLedger,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_running_read import (
    TickRunningRead,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_orchestrator import (
    EnumTickFailureReason,
    EnumTickMode,
    EnumTickSkipReason,
    EnumTickStatus,
    ModelTickComparedEvent,
    ModelTickFailedEvent,
    ModelTickLivenessRead,
    ModelTickRequest,
    ModelTickResult,
    ModelTickSkippedRecord,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_overlay import (
    ModelTickOrchestratorOverlay,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_running_read import (
    ModelTickRunningRead,
)
from omnimarket.nodes.node_pr_landing_tick_reducer import HandlerPrLandingTickReducer

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
COMPARED_LEDGER_NAME = "compared-controller-ticks.jsonl"


class ProtocolControllerTickLedger(Protocol):
    """The compared-tick ledger and its audit (the snapshot effect node's handler)."""

    def handle(
        self, request: ModelControllerTickLedgerRequest
    ) -> ModelControllerTickLedgerResult: ...


def node_name() -> str:
    """The node's name as the contract declares it: what the floor's emission chains are filed under."""
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    return str(contract["name"])


def contract_topics() -> tuple[str, str]:
    """The compared and the failed topic, as the contract declares them."""
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    terminal = contract["runtime_dispatch"]["terminal_events"]
    return terminal["success"], terminal["failure"]


def rerun_topics() -> tuple[str, str]:
    """The completed and failed topics the tick publishes on."""
    topics = HandlerPrLandingTickOrchestrator.load_rerun_request_topics()
    if topics.failure is None:
        raise ValueError("rerun_request requires a failed_topic")
    return topics.success, topics.failure


class _WriteRaisedError(Exception):
    """The writer raised after this many writes had gone out; kept so the failure still accounts for them."""

    def __init__(self, performed: int) -> None:
        super().__init__(performed)
        self.performed = performed


class HandlerPrLandingTickOrchestrator:
    """One tick: decide, reduce per pull request, publish. Writes only in an enabled act mode."""

    def __init__(
        self,
        *,
        decider: ProtocolTickDecider | None = None,
        reducer: HandlerPrLandingTickReducer | None = None,
        writer: ProtocolTickWriter | None = None,
        publisher: ProtocolTickPublisher | None = None,
        act_enabled: bool = False,
        emission_sink: ProtocolEmissionSink | None = None,
        floor_piece: int | None = None,
        emission_backend: str = "in_memory",
        drill: bool = False,
        cutover_repository: str | None = None,
        script_out_of_scope: tuple[str, ...] = (),
        rerun_limit: int | None = None,
        rerun_ledger: ProtocolRerunLedger | None = None,
        rerun_decider: HandlerPrLandingRerunRequest | None = None,
        liveness_reader: ProtocolTickLivenessReader | None = None,
        max_liveness_reads: int = 0,
        ledger_appender: ProtocolTickLedgerAppender | None = None,
        tick_ledger: ProtocolControllerTickLedger | None = None,
        overlay: ModelTickOrchestratorOverlay | None = None,
    ) -> None:
        self._decider: ProtocolTickDecider = decider or NodePathDecider()
        self._reducer = reducer or HandlerPrLandingTickReducer()
        self._writer: ProtocolTickWriter = writer or InMemoryTickWriter()
        self._publisher: ProtocolTickPublisher = publisher or InMemoryTickPublisher()
        self._act_enabled = act_enabled
        # The floor reads one chain per tick: a start, then a success or a typed failure.
        self._emission_sink = emission_sink
        self._floor_piece = floor_piece
        self._emission_backend = emission_backend
        self._drill = drill
        self._cutover_repository = cutover_repository
        # each controller tick is compared once (OMN-23757): in this object's memory, and across
        # passes when a ledger is injected
        self._tick_ledger = tick_ledger
        self._overlay = overlay
        self._compared_here: set[tuple[int, datetime]] = set()
        self._script_out_of_scope = script_out_of_scope
        self._compared_topic, self._failed_topic = contract_topics()
        # the per-head limit comes from the overlay; with none declared nothing is granted (OMN-23830)
        self._rerun_limit = rerun_limit
        self._rerun_ledger: ProtocolRerunLedger = rerun_ledger or InMemoryRerunLedger()
        self._rerun_decider = rerun_decider or HandlerPrLandingRerunRequest()
        self._rerun_completed_topic, self._rerun_failed_topic = rerun_topics()
        # the liveness read is the trigger of node_pr_landing_liveness_read_effect (OMN-26024): observation only
        self._liveness_reader = liveness_reader
        self._max_liveness_reads = max_liveness_reads
        # the tick is the caller of node_running_read_due_compute (OMN-26549): its requests go to the ledger appender, in act mode only
        self._running_read = TickRunningRead(
            appender=ledger_appender or InMemoryTickLedgerAppender()
        )

    @staticmethod
    def load_rerun_request_topics() -> ModelScmTopics:
        """The request and both answers share the tick contract's rerun_request section."""
        contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
        section = contract["rerun_request"]
        return ModelScmTopics(
            command=section["command_topic"],
            success=section["completed_topic"],
            failure=section["failed_topic"],
        )

    @staticmethod
    def rerun_request_refusal(repository: str, command_topic: str) -> str | None:
        """Why the configured tick cannot act, before the caller publishes or waits."""
        # The snapshot source also imports this handler to run the tick.
        from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_sources import (
            load_tick_overlay,
        )

        try:
            tick = load_tick_overlay()
        except (OSError, ValueError):
            return "the landing tick configuration is unreadable"
        if not tick.act_enabled:
            return "the landing tick only observes"
        if tick.github_mode is not EnumPrLandingGithubMode.ENFORCE:
            return "the landing tick runs in dry_run mode"
        if tick.cutover_repository != repository:
            return f"the landing tick does not act on repository {repository}"
        if tick.rerun_requests is None:
            return "the landing tick has no rerun_requests reader"
        if tick.rerun_requests.request_topic not in (None, command_topic):
            return "the landing tick reads a different rerun request topic"
        return None

    def _performed_in(
        self, request: ModelTickRequest, decision: ModelLandingDecision
    ) -> int:
        """Perform the decision's actions, in an enabled act mode only; otherwise none."""
        if request.mode is not EnumTickMode.ACT:
            return 0
        performed = 0
        for action in decision.actions:
            try:
                if self._writer.perform(action, request.facts):
                    performed += 1
            except Exception as exc:
                raise _WriteRaisedError(performed) from exc
        return performed

    def _failed(
        self,
        request: ModelTickRequest,
        reason: EnumTickFailureReason,
        detail: str,
    ) -> ModelTickResult:
        self._publisher.publish(
            self._failed_topic,
            ModelTickFailedEvent(
                correlation_id=request.correlation_id,
                mode=request.mode,
                tick=request.facts.tick,
                reason=reason,
                detail=detail,
            ),
        )
        return ModelTickResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            status=EnumTickStatus.FAILED,
            tick=request.facts.tick,
            equal=False,
            failure_reason=reason,
            failure_detail=detail,
        )

    def _compared_journal(self) -> str | None:
        """The overlay's compared_ticks_journal, else the file beside emission_journal."""
        overlay = self._overlay
        if overlay is None:
            return None
        if overlay.compared_ticks_journal is not None:
            return overlay.compared_ticks_journal
        if overlay.emission_journal is None:
            return None
        return str(Path(overlay.emission_journal).with_name(COMPARED_LEDGER_NAME))

    def _is_repeat(self, request: ModelTickRequest) -> bool:
        controller = request.controller
        if controller is None:
            return False
        key = (controller.controller_tick, controller.observed_at)
        if key in self._compared_here:
            return True
        if self._tick_ledger is None:
            return False
        held = self._tick_ledger.handle(
            ModelControllerTickLedgerRequest(journal_path=self._compared_journal())
        )
        return key in {(t.controller_tick, t.observed_at) for t in held.compared}

    def _remember(self, request: ModelTickRequest) -> None:
        controller = request.controller
        if controller is None:
            return
        self._compared_here.add((controller.controller_tick, controller.observed_at))
        if self._tick_ledger is not None:
            self._tick_ledger.handle(
                ModelControllerTickLedgerRequest(
                    journal_path=self._compared_journal(),
                    record=ModelComparedTick(
                        controller_tick=controller.controller_tick,
                        observed_at=controller.observed_at,
                    ),
                )
            )

    def _skipped(self, request: ModelTickRequest) -> ModelTickResult:
        """A repeated record: nothing compared or published; its rerun requests are still answered."""
        controller_tick = (
            request.controller.controller_tick if request.controller else None
        )
        return ModelTickResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            status=EnumTickStatus.SKIPPED,
            tick=request.facts.tick,
            equal=False,
            controller_tick=controller_tick,
            skip_reason=EnumTickSkipReason.DUPLICATE_CONTROLLER_TICK,
            rerun_answers=self._answer_reruns(request)
            if request.rerun_requests
            else (),
        )

    def pass_line(
        self,
        results: tuple[ModelTickResult, ...],
        skipped: tuple[ModelTickSkippedRecord, ...],
        rerun_skipped: tuple[ModelTickSkippedRecord, ...] | None,
        now: datetime,
    ) -> dict[str, object]:
        """The one line a pass prints and writes to last-run.json, with the audit when declared."""
        failed = sum(result.status is EnumTickStatus.FAILED for result in results)
        repeats = tuple(
            ModelTickSkippedRecord(
                position=position,
                reason=result.skip_reason,
                detail=f"controller tick {result.controller_tick}",
            )
            for position, result in enumerate(results)
            if result.skip_reason is not None
        )
        line: dict[str, object] = {
            "status": (
                "no_records" if not results else "failed" if failed else "compared"
            ),
            "mode": "observe",
            "records": len(results),
            "compared": sum(r.status is EnumTickStatus.COMPARED for r in results),
            "failed": failed,
            "equal": sum(result.equal for result in results),
            "ticks": [result.tick for result in results],
            "compared_prs": sum(len(result.compared_prs) for result in results),
            "agreed_prs": sum(len(result.agreed_prs) for result in results),
            "controller_ticks": sorted(
                {r.controller_tick for r in results if r.controller_tick is not None}
            ),
            "divergent": sorted(
                {d.subject for result in results for d in result.divergences}
            ),
            "skipped": [row.model_dump(mode="json") for row in (*skipped, *repeats)],
        }
        if rerun_skipped is not None:
            answers = [a for result in results for a in result.rerun_answers]
            line["rerun_requests"] = {
                "answered": len(answers),
                "verdicts": sorted({a.verdict.value for a in answers}),
                "skipped": [row.model_dump(mode="json") for row in rerun_skipped],
            }
        audit = self._overlay.controller_tick_audit if self._overlay else None
        if audit is not None and self._tick_ledger is not None:
            found = self._tick_ledger.handle(
                ModelControllerTickLedgerRequest(
                    journal_path=self._compared_journal(),
                    audit=ModelControllerTickAuditSpec(
                        controller_ticks_path=audit.controller_ticks_path,
                        tail_bytes=audit.tail_bytes,
                        grace_seconds=audit.grace_seconds,
                        now=now,
                    ),
                )
            ).audit
            if found is not None:
                line["controller_tick_audit"] = found.model_dump(mode="json")
        if self._liveness_reader is not None:
            line["liveness_reads"] = [
                read.model_dump(mode="json")
                for result in results
                for read in result.liveness_reads
            ]
        return line

    def handle(self, request: ModelTickRequest) -> ModelTickResult:
        if self._is_repeat(request):
            return self._skipped(request)
        chain = self._chain(request)
        if chain is not None:
            chain.start()
        try:
            result = self._compare(request)
        except Exception as exc:
            # a stage after the decision raised: the floor chain still ends, with the completed writes counted
            written = exc.performed if isinstance(exc, _WriteRaisedError) else 0
            cause = (
                exc.__cause__
                if isinstance(exc, _WriteRaisedError) and exc.__cause__
                else exc
            )
            result = ModelTickResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status=EnumTickStatus.FAILED,
                tick=request.facts.tick,
                equal=False,
                writes_performed=written,
                failure_reason=EnumTickFailureReason.TICK_STAGE_RAISED,
                failure_detail=f"{type(cause).__name__}; writes_performed={written}",
            )
        if request.rerun_requests:
            result = result.model_copy(
                update={"rerun_answers": self._answer_reruns(request)}
            )
        if self._liveness_reader is not None and (
            result.status is EnumTickStatus.COMPARED
        ):
            result = result.model_copy(
                update={"liveness_reads": self._read_liveness(request, result)}
            )
        running_read = self._running_read_step(request)
        if running_read is not None:
            result = result.model_copy(update={"running_read": running_read})
        if result.status is EnumTickStatus.COMPARED:
            self._remember(request)
        if chain is not None:
            if result.status is EnumTickStatus.COMPARED:
                chain.success(
                    {
                        "subjects": len(result.rows),
                        "divergent_subjects": len(result.divergences),
                        "node_actions": result.node_actions,
                        "writes_performed": result.writes_performed,
                        "recorded_written": int(result.recorded_written),
                    }
                )
            else:
                chain.failure(
                    result.failure_reason.value if result.failure_reason else "failed",
                    result.failure_detail,
                )
        return result

    def _running_read_step(
        self, request: ModelTickRequest
    ) -> ModelTickRunningRead | None:
        """Write the due row of each merge and read the due rows at this tick (OMN-26549).

        Requests go out in an enabled act mode only; observe and replay name what they would send. A step that
        raises is a refusal on the result, never a failed tick: the comparison is already settled.
        """
        try:
            return self._running_read.run(
                request, sends=request.mode is EnumTickMode.ACT and self._act_enabled
            )
        except Exception as exc:
            return ModelTickRunningRead(
                refusals=(f"the running-read step raised {type(exc).__name__}",)
            )

    def _read_liveness(
        self, request: ModelTickRequest, result: ModelTickResult
    ) -> tuple[ModelTickLivenessRead, ...]:
        """Read the liveness of each compared pull request head, after the comparison is final (OMN-26024).

        Observation only: the comparison in ``result`` is already settled and nothing here is written back into
        the facts or the decision, so a read, its failure or its published event cannot change a landing decision.
        The compared scope is the cutover repository's pull requests (every one when none is named), at most
        ``max_liveness_reads`` of them, in pull request order.
        """
        reader = self._liveness_reader
        if reader is None:
            return ()
        scope = self._cutover_repository
        heads = sorted(
            (pr.pr, pr.head_sha)
            for pr in request.facts.prs
            if scope is None or pr.pr.partition("#")[0] == scope
        )
        reads: list[ModelTickLivenessRead] = []
        for pr, head in heads[: self._max_liveness_reads]:
            try:
                reads.append(reader.read(pr, head))
            except (
                Exception
            ) as exc:  # a reader that raises is an unreadable read, never a failed tick
                reads.append(
                    ModelTickLivenessRead(
                        pr=pr,
                        head_sha=head,
                        read=EnumLivenessRead.UNREADABLE,
                        detail=f"the liveness read raised {type(exc).__name__}",
                    )
                )
        return tuple(reads)

    def _answer_reruns(
        self, request: ModelTickRequest
    ) -> tuple[ModelLandingRerunAnswer, ...]:
        """Answer each open rerun request once, in order, from this tick's facts (OMN-23830).

        The request is a fact the tick reads: the decision node's rule set is untouched and the
        rerun decision node answers. A granted re-run goes out through the one writer in an enabled
        act mode; observe and replay record would_rerun and write nothing. Observe grants are kept
        apart from act grants, so a request seen in observe is still granted once when acting
        begins, and replay keeps no ledger at all.
        """
        facts_by_pr = {pr.pr: pr for pr in request.facts.prs}
        acting = request.mode is EnumTickMode.ACT
        scope = "act" if acting else request.mode.value
        answers: list[ModelLandingRerunAnswer] = []
        local: dict[str, list[ModelRerunGrant]] = {}
        for ask in request.rerun_requests:
            # replay keeps no ledger: its grants are this tick's own; otherwise the ledger holds them all
            kept = (
                tuple(local.get(ask.pr, ()))
                if request.mode is EnumTickMode.REPLAY
                else self._rerun_ledger.granted(f"{scope}:{ask.pr}")
            )
            answer = self._rerun_decider.handle(
                ModelRerunDecideInput(
                    request=ask,
                    current=facts_by_pr.get(ask.pr),
                    granted=kept,
                    max_reruns_per_head=self._rerun_limit or 0,
                )
            )
            if answer.verdict is EnumRerunVerdict.RERUN:
                grant = ModelRerunGrant(head_sha=ask.head_sha, job=ask.job)
                if acting:
                    written = self._writer.perform(
                        ModelLandingAction(
                            kind=EnumLandingActionKind.RERUN,
                            subject=ask.pr,
                            head_sha=ask.head_sha,
                        ),
                        request.facts,
                    )
                    answer = answer.model_copy(
                        update={
                            "written": written,
                            "detail": "" if written else "the writer sent no re-run",
                        }
                    )
                    if not written:
                        answers.append(answer)
                        self._publish_rerun(answer)
                        continue
                else:
                    answer = answer.model_copy(update={"would_rerun": True})
                local.setdefault(ask.pr, []).append(grant)
                if request.mode is not EnumTickMode.REPLAY:
                    self._rerun_ledger.record(f"{scope}:{ask.pr}", grant)
            answers.append(answer)
            self._publish_rerun(answer)
        return tuple(answers)

    def _publish_rerun(self, answer: ModelLandingRerunAnswer) -> None:
        self._publisher.publish(
            self._rerun_failed_topic
            if answer.verdict.is_refusal
            else self._rerun_completed_topic,
            answer,
        )

    def _chain(self, request: ModelTickRequest) -> ChainEmitter | None:
        if self._emission_sink is None or self._floor_piece is None:
            return None
        return ChainEmitter(
            self._emission_sink,
            node=node_name(),
            piece=self._floor_piece,
            correlation_id=request.correlation_id.hex,
            backend=self._emission_backend,
            drill=self._drill,
            origin="real",
        )

    def _compare(self, request: ModelTickRequest) -> ModelTickResult:
        if request.mode is EnumTickMode.ACT and not self._act_enabled:
            return self._failed(
                request,
                EnumTickFailureReason.ACT_NOT_ENABLED,
                "the overlay does not enable act mode",
            )
        if request.controller is not None and request.mode in (
            EnumTickMode.OBSERVE,
            EnumTickMode.REPLAY,
            EnumTickMode.ACT,
        ):
            try:
                decision = self._decider.decide(request.facts, request.fair_share)
            except Exception as exc:
                return self._failed(
                    request, EnumTickFailureReason.DECISION_RAISED, type(exc).__name__
                )
            scope = self._cutover_repository
            node_projected = self._projected(decision, scope, request.facts.tick)
            # the controller's real decision for the tick: its decision rows, in scope, as the
            # carry holds them (it carries no facts to recompute them from)
            controller_projected = node_projected.model_copy(
                update={
                    "actions": tuple(
                        ModelLandingAction.model_construct(
                            kind=row.kind, subject=row.subject
                        )
                        for row in request.controller.decisions
                        if scope is None or row.subject.partition("#")[0] == scope
                    )
                }
            )
            reduced = self._reducer.handle(
                ModelTickReduceInput(
                    decision=node_projected, recorded=controller_projected
                )
            )
            divergent_subjects = {d.subject for d in reduced.divergences}
            compared_prs = tuple(
                sorted(
                    {
                        pr.pr
                        for pr in request.facts.prs
                        if scope is None or pr.pr.partition("#")[0] == scope
                    }
                )
            )
            agreed_prs = tuple(
                pr for pr in compared_prs if pr not in divergent_subjects
            )
            writes = self._performed_in(request, decision)
            result = ModelTickResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status=EnumTickStatus.COMPARED,
                tick=reduced.tick,
                equal=reduced.equal,
                rows=reduced.rows,
                divergences=reduced.divergences,
                node_actions=len(decision.actions),
                recorded_actions=len(controller_projected.actions),
                writes_performed=writes,
                recorded_written=False,
                controller_tick=request.controller.controller_tick,
                compared_prs=compared_prs,
                agreed_prs=agreed_prs,
            )
            self._publisher.publish(
                self._compared_topic,
                ModelTickComparedEvent(
                    correlation_id=request.correlation_id,
                    mode=request.mode,
                    tick=reduced.tick,
                    equal=reduced.equal,
                    divergent_subjects=tuple(d.subject for d in reduced.divergences),
                    node_actions=result.node_actions,
                    recorded_actions=result.recorded_actions,
                    writes_performed=writes,
                    controller_tick=request.controller.controller_tick,
                    compared_prs=len(compared_prs),
                    agreed_prs=len(agreed_prs),
                ),
            )
            return result
        recorded = request.recorded_decision
        only: str | None = None
        if recorded is None:
            only = self._written_record_repository(request)
            if only is None:
                return self._failed(
                    request,
                    EnumTickFailureReason.CONTROLLER_TICK_MISSING
                    if request.mode is EnumTickMode.OBSERVE
                    else EnumTickFailureReason.RECORDED_DECISION_MISSING,
                    self._missing_detail(request),
                )
        try:
            decision = self._decider.decide(request.facts, request.fair_share)
        except Exception as exc:
            return self._failed(
                request, EnumTickFailureReason.DECISION_RAISED, type(exc).__name__
            )
        if recorded is None:
            decision = decision.model_copy(
                update={
                    "actions": tuple(
                        a
                        for a in decision.actions
                        if a.subject.partition("#")[0] == only
                    )
                }
            )
            # the old controller reads no facts and decides nothing for a repository it rules
            # out of scope: its recorded decision for that repository is no action
            recorded = decision.model_copy(update={"actions": ()})
        reduced = self._reducer.handle(
            ModelTickReduceInput(decision=decision, recorded=recorded)
        )
        writes = self._performed_in(request, decision)
        result = ModelTickResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            status=EnumTickStatus.COMPARED,
            tick=reduced.tick,
            equal=reduced.equal,
            rows=reduced.rows,
            divergences=reduced.divergences,
            node_actions=len(decision.actions),
            recorded_actions=len(recorded.actions),
            writes_performed=writes,
            recorded_written=only is not None,
        )
        self._publisher.publish(
            self._compared_topic,
            ModelTickComparedEvent(
                correlation_id=request.correlation_id,
                mode=request.mode,
                tick=reduced.tick,
                equal=reduced.equal,
                divergent_subjects=tuple(d.subject for d in reduced.divergences),
                node_actions=result.node_actions,
                recorded_actions=result.recorded_actions,
                writes_performed=writes,
            ),
        )
        return result

    def _projected(
        self,
        decision: ModelLandingDecision,
        scope: str | None,
        tick: int,
    ) -> ModelLandingDecision:
        """The decision's comparison projection (OMN-23665): its in-scope actions, stripped.

        Only the actions whose subject's repository is in scope carry through, each stripped of
        the brief, lease, attempt and owner state the controller's log does not carry; every other
        section (and the next state) is emptied and the tick is set on both sides, so the two projections compare on
        their actions. model_copy runs no validators, so a dispatch worker without its brief
        is fine.
        """
        kept = tuple(
            action.model_copy(
                update={
                    "brief": None,
                    "cause_brief": None,
                    "lease_id": None,
                    "attempts": (),
                    "members": (),
                    "owner": None,
                    "dedupe_key": None,
                    "head_sha": None,
                }
            )
            for action in decision.actions
            if scope is None or action.subject.partition("#")[0] == scope
        )
        return decision.model_copy(
            update={
                "tick": tick,
                "actions": kept,
                "observed_actions": (),
                "recorded_outcomes": (),
                "degraded": (),
                "violations": (),
                "companion_verdicts": (),
                "observe_only_refused": (),
                "gates": (),
                "land_skips": (),
                "liveness_unread": (),
                "next_state": ModelLandingControllerState(),
            }
        )

    def _written_record_repository(self, request: ModelTickRequest) -> str | None:
        """The repository whose recorded decision act mode writes, or None when it may not.

        Only act mode writes it (OMN-23458): the snapshot step's records carry no recorded decision,
        and the old controller's decision for a repository it rules out of scope is no action. Observe
        mode never assumes a decision: a record with no controller tick is unread
        (controller_tick_missing, OMN-22921), because the controller does decide the cutover
        repository, so an assumed no action there compared the node with a decision nobody made.
        """
        if (
            request.mode is EnumTickMode.ACT
            and self._cutover_repository is not None
            and self._cutover_repository in self._script_out_of_scope
        ):
            return self._cutover_repository
        return None

    def _missing_detail(self, request: ModelTickRequest) -> str:
        if request.mode is EnumTickMode.OBSERVE:
            return (
                "the record carries no controller tick, so there is no decision of the old "
                "controller to compare with; none is assumed"
            )
        if request.mode is not EnumTickMode.ACT:
            return "no recorded decision to compare with"
        if self._cutover_repository is None:
            return "no recorded decision to compare with, and act mode names no cutover repository"
        return (
            f"no recorded decision to compare with, and the cutover repository "
            f"{self._cutover_repository} is not one the old controller rules out of scope, "
            "so its decision must be recorded"
        )


__all__: list[str] = [
    "HandlerPrLandingTickOrchestrator",
    "contract_topics",
    "node_name",
    "rerun_topics",
]
