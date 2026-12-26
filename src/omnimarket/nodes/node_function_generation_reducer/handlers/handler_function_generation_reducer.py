# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationReducer: the pure rule of one generation run (OMN-28423).

Definition-B: ``handle(ModelGenerationReduceInput) -> ModelGenerationReduceOutput``. No clock, file or network.
Exemplar: ``node_code_eval_trial_reducer`` (stored state and one message give the next state and the emissions).

The same rule serves every level (the level is a field of a gate):

1. a part's functions are asked of a model all at once, each alone;
2. an answer is judged alone, its callees replaced by stand-ins; it joins only after it passed;
3. every function ready: the part is tested; every part passed: the workflow is tested;
4. a verdict is kept when more required tests pass, or as many with the asked test among them in a set not yet seen;
5. one failing test is asked about again, the least asked first; a fault found above the function level is first
   sent down as a new function test that fails on the present code;
6. tries without progress reaching the stored limit close the run as stuck;
7. a call that ended without an answer, or whose answer was refused, is no try: it is asked again until the
   stored limit of such calls, then the run closes as unserved;
8. time comes from the runtime tick alone: a call still unanswered the stored time after a tick first saw it
   counts as a call that ended without an answer;
9. every question names each of its pieces by kind, content hash, source file and commit, kept by the hash of the
   package; the selection policy says which optional pieces go in; a run or piece without a source is refused;
10. a trial asks each task once with and once without one optional piece and judges both by the contract's checks.
    Only that gives a scored row that claims; a task with a call that was not served is judged in no arm. An
    ordinary run reports its optional pieces as observational rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid5

from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.enums.enum_proof_class import EnumProofClass
from omnimarket.events.capsule_feedback import (
    EnumRowAttributionClass,
    ModelPairedEvidence,
    ModelScoredRuntimeRow,
)
from omnimarket.models.context_selection.model_selection_request import (
    ModelContextSelectionRequest,
)
from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    PAIRED_SCOPE_PREFIX,
    EnumGateStatus,
    EnumGenerationLevel,
    EnumRunOutcome,
    ModelArmResult,
    ModelDoneCheck,
    ModelGateState,
    ModelGenerationEnded,
    ModelGenerationReduceInput,
    ModelGenerationReduceOutput,
    ModelGenerationRunRequest,
    ModelGenerationState,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelSuppliedPiece,
    ModelTestRunCompleted,
    ModelTestRunRequest,
)
from omnimarket.models.function_generation.model_messages import (
    ModelFailedAnswer,
    ModelPendingCall,
    ModelRepairOrigin,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.container.container_inmemory import (
    bind_selection_policy,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import pieces, render
from omnimarket.nodes.node_function_generation_reducer.handlers.decisions import (
    choose_failing_test,
    judge_trial,
    keeps_answer,
    overdue_calls,
)

_WORKFLOW = "workflow"
_IMPORTS = "imports"
_WITH = "with"
_WITHOUT = "without"


class ProtocolSelectionPolicy(Protocol):
    def handle(self, request: ModelContextSelectionRequest) -> object: ...


def _gate_key(level: EnumGenerationLevel, item: str) -> str:
    return f"{level.value}:{item}"


class _Run:
    """One transition: a mutable copy of the state and what it sends."""

    def __init__(
        self, state: ModelGenerationState, policy: ProtocolSelectionPolicy
    ) -> None:
        self.base = state
        self.policy = policy
        self.packages = dict(state.packages)
        self.arms = dict(state.arms)
        self.contract = state.contract
        self.specs = state.contract.functions()
        self.part_index = state.part_index
        self.sent = state.sent
        self.records = state.records
        self.now = state.emitted_at
        self.bodies = dict(state.bodies)
        self.candidates = dict(state.candidates)
        self.ready = set(state.ready)
        self.proven = set(state.proven)
        self.added = dict(state.added_checks)
        self.origins = dict(state.origins)
        self.gates = dict(state.gates)
        self.pending = dict(state.pending)
        self.outcome = state.outcome
        self.emissions: list[
            ModelDelegationRequest
            | ModelTestRunRequest
            | ModelGenerationTaskRequested
            | ModelGenerationVerdict
            | ModelGenerationEnded
            | ModelScoredRuntimeRow
        ] = []

    def state(self) -> ModelGenerationState:
        return self.base.model_copy(
            update={
                "part_index": self.part_index,
                "sent": self.sent,
                "records": self.records,
                "emitted_at": self.now,
                "bodies": self.bodies,
                "candidates": self.candidates,
                "ready": frozenset(self.ready),
                "proven": frozenset(self.proven),
                "added_checks": self.added,
                "origins": self.origins,
                "gates": self.gates,
                "pending": self.pending,
                "outcome": self.outcome,
                "packages": self.packages,
                "arms": self.arms,
            }
        )

    # -- sending -------------------------------------------------------------

    def _next_id(self) -> UUID:
        self.sent += 1
        return uuid5(self.base.run_id, f"{self.base.contract_hash}:{self.sent}")

    def gate(self, level: EnumGenerationLevel, item: str) -> ModelGateState:
        key = _gate_key(level, item)
        return self.gates.get(key) or ModelGateState(level=level, item=item)

    def put_gate(self, gate: ModelGateState) -> None:
        self.gates[_gate_key(gate.level, gate.item)] = gate

    def selected(self, arm: str = "") -> frozenset[str]:
        """The pieces of the next question: the policy's answer, then the trial's arm."""
        assert self.base.source is not None
        offered = pieces.candidates(
            self.base.source,
            self.base.optional_pieces,
            self.base.stored_scores,
            model=self.base.model,
            min_paired_cases=self.base.limits.min_paired_cases,
        )
        answer = self.policy.handle(ModelContextSelectionRequest(candidates=offered))
        kept = {row.source for row in getattr(answer, "selections", ())}
        trial = pieces.on_trial(self.base.optional_pieces, self.base.trial_piece)
        if arm and trial is not None:
            if arm == _WITH:
                kept.add(pieces.stable_id(trial))
            elif arm == _WITHOUT:
                kept.discard(pieces.stable_id(trial))
        return frozenset(kept)

    def ask(
        self,
        function: str,
        call: ModelPendingCall,
        failing: ModelDoneCheck | None = None,
        error: str = "",
        failed_answers: Sequence[tuple[str, str]] = (),
    ) -> None:
        assert self.base.source is not None
        prompt, named = pieces.question(
            self.base.source,
            self.base.optional_pieces,
            render.task_pieces(
                self.contract,
                function,
                self.bodies,
                failing,
                error,
                failed_answers,
                self.records,
            ),
            self.selected(call.arm),
        )
        package = pieces.package_hash(named)
        self.packages[package] = named
        self.send_delegation(
            function, prompt, call.model_copy(update={"package_hash": package})
        )

    def send_delegation(
        self, function: str, prompt: str, call: ModelPendingCall
    ) -> None:
        correlation_id = self._next_id()
        request = ModelDelegationRequest(
            prompt=prompt,
            task_type="code_generation",
            correlation_id=correlation_id,
            emitted_at=self.now,
        )
        self.pending[str(correlation_id)] = call.model_copy(
            update={"delegation": request}
        )
        part = self.contract.parts[self.part_index].name
        self.emissions.append(request)
        self.emissions.append(
            ModelGenerationTaskRequested(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                part=part,
                function=function,
                task_correlation_id=correlation_id,
                failing_check=call.asked_check,
                context_package_hash=call.package_hash,
                context_pieces=self.packages[call.package_hash],
                arm=call.arm,
            )
        )

    def send_tests(
        self,
        call: ModelPendingCall,
        level: EnumGenerationLevel,
        item: str,
        module: str,
        own: tuple[ModelDoneCheck, ...],
        down: tuple[ModelDoneCheck, ...] = (),
        stand_ins: bool = False,
    ) -> None:
        correlation_id = self._next_id()
        request = ModelTestRunRequest(
            correlation_id=correlation_id,
            run_id=self.base.run_id,
            contract_hash=self.base.contract_hash,
            level=level,
            item=item,
            module_source=module,
            joined_source=(
                render.module_source(
                    self.contract, self._joined_bodies(item), list(self.specs)
                )
                if down
                else ""
            ),
            test_source=render.level_test_source(self.contract, own, down, stand_ins),
            check_ids=tuple(c.id for c in (*own, *down)),
        )
        self.pending[str(correlation_id)] = call.model_copy(
            update={"test_run": request}
        )
        self.emissions.append(request)

    def _joined_bodies(self, function: str) -> dict[str, str]:
        bodies = dict(self.bodies)
        if function in self.candidates:
            bodies[function] = self.candidates[function]
        return bodies

    def check_imports(self) -> None:
        """The contract's import lines are run by the test effect before the first task."""
        checks = render.import_checks(self.contract)
        correlation_id = self._next_id()
        request = ModelTestRunRequest(
            correlation_id=correlation_id,
            run_id=self.base.run_id,
            contract_hash=self.base.contract_hash,
            level=EnumGenerationLevel.FUNCTION,
            item=_IMPORTS,
            module_source="",
            test_source=render.import_test_source(self.contract),
            check_ids=tuple(checks),
        )
        self.pending[str(correlation_id)] = ModelPendingCall(
            gate=_gate_key(EnumGenerationLevel.FUNCTION, _IMPORTS),
            imports=True,
            test_run=request,
        )
        self.emissions.append(request)

    def on_imports(self, results: ModelTestRunCompleted) -> None:
        checks = render.import_checks(self.contract)
        for result in results.results:
            if not result.passed:
                self.close(
                    EnumRunOutcome.REFUSED,
                    level=EnumGenerationLevel.FUNCTION,
                    item=_IMPORTS,
                    test=result.check_id,
                    error=f"{checks[result.check_id][0]}: {result.error}",
                )
                return
        self.records = tuple(r.detail for r in results.results if r.detail)
        self.start_part()

    def start_trial(self) -> None:
        for function in self.specs:
            for arm in (_WITH, _WITHOUT):
                self.ask(
                    function,
                    ModelPendingCall(
                        function=function,
                        gate=_gate_key(EnumGenerationLevel.FUNCTION, function),
                        arm=arm,
                    ),
                )

    def start_part(self) -> None:
        if self.base.trial_piece:
            self.start_trial()
            return
        for spec in self.contract.parts[self.part_index].functions:
            self.send_tests(
                ModelPendingCall(
                    function=spec.name,
                    gate=_gate_key(EnumGenerationLevel.FUNCTION, spec.name),
                    proof=True,
                ),
                EnumGenerationLevel.FUNCTION,
                spec.name,
                render.lone_module_source(self.contract, spec.name, spec.wrong_body),
                spec.done,
                stand_ins=True,
            )
            self.ask(
                spec.name,
                ModelPendingCall(
                    function=spec.name,
                    gate=_gate_key(EnumGenerationLevel.FUNCTION, spec.name),
                ),
            )

    def test_function(self, function: str, asked: str, baseline: bool = False) -> None:
        body = self.candidates.get(function) or self.bodies[function]
        if baseline:
            body = self.bodies[function]
        spec = self.specs[function]
        self.send_tests(
            ModelPendingCall(
                function=function,
                gate=_gate_key(EnumGenerationLevel.FUNCTION, function),
                asked_check=asked,
                baseline=baseline,
            ),
            EnumGenerationLevel.FUNCTION,
            function,
            render.lone_module_source(self.contract, function, body),
            spec.done,
            self.added.get(function, ()),
            stand_ins=True,
        )

    def level_checks(self, gate: ModelGateState) -> tuple[ModelDoneCheck, ...]:
        if gate.level is EnumGenerationLevel.WORKFLOW:
            return self.contract.workflow.done
        part = next(p for p in self.contract.parts if p.name == gate.item)
        return (*part.level.done, *self.added.get(_gate_key(gate.level, gate.item), ()))

    def part_of(self, function: str) -> str:
        return next(
            p.name
            for p in self.contract.parts
            if function in {f.name for f in p.functions}
        )

    def test_level(self, level: EnumGenerationLevel, part: str = "") -> None:
        item = _WORKFLOW
        if level is EnumGenerationLevel.PART:
            item = part or self.contract.parts[self.part_index].name
        gate = self.gate(level, item)
        key = _gate_key(level, item)
        asked = next((o.check.id for o in self.origins.values() if o.gate == key), "")
        self.send_tests(
            ModelPendingCall(gate=key, asked_check=asked),
            level,
            item,
            render.module_source(self.contract, self.bodies, list(self.specs)),
            self.level_checks(gate),
        )

    # -- closing -------------------------------------------------------------

    def close(self, outcome: EnumRunOutcome, **named: object) -> None:
        self.outcome = outcome
        self.pending = {}
        if not self.base.trial_piece and outcome in (
            EnumRunOutcome.WORKS,
            EnumRunOutcome.STUCK,
        ):
            self.observe(outcome is EnumRunOutcome.WORKS)
        source = ""
        if outcome is EnumRunOutcome.WORKS:
            source = render.module_source(self.contract, self.bodies, list(self.specs))
        self.emissions.append(
            ModelGenerationEnded.model_validate(
                {
                    "run_id": self.base.run_id,
                    "contract_hash": self.base.contract_hash,
                    "outcome": outcome,
                    "module_source": source,
                    **named,
                }
            )
        )

    # -- scored rows -----------------------------------------------------------

    def scored(
        self,
        piece: ModelSuppliedPiece,
        rate: float,
        *,
        paired: bool,
        model: str,
        cost_per_success: float = 0.0,
        evidence: ModelPairedEvidence | None = None,
    ) -> None:
        """A row of one optional piece; only a paired one claims."""
        self.emissions.append(
            ModelScoredRuntimeRow(
                factor=piece.factor,
                content=piece.content,
                source_artifact=piece.source_artifact,
                source_commit=piece.source_commit,
                validity_scope=(PAIRED_SCOPE_PREFIX if paired else "run:")
                + pieces.JOB_KIND,
                final_success_rate=rate,
                first_pass_rate=rate,
                cost_per_success_usd=cost_per_success,
                proof_class=EnumProofClass.RUNTIME_OBSERVED_ONLY,
                attribution_class=(
                    EnumRowAttributionClass.CONTROLLED_INTERVENTION
                    if paired
                    else EnumRowAttributionClass.OBSERVATIONAL
                ),
                routing_source=f"delegation:{model}",
                event_timestamp=self.now,
                evidence=evidence,
            )
        )

    def observe(self, worked: bool) -> None:
        sent = {p.content_hash for package in self.packages.values() for p in package}
        for piece in pieces.offered(self.base.optional_pieces):
            if pieces.content_hash(piece.content) in sent:
                self.scored(piece, float(worked), paired=False, model="unrecorded")

    def judge_arms(self) -> None:
        """Every task judged in both arms: one row for the piece on trial."""
        pairs = [
            (
                self.arms[f"{f}#{_WITH}"],
                self.arms[f"{f}#{_WITHOUT}"],
            )
            for f in self.specs
        ]
        score, controlled = judge_trial(
            [(a.passed, a.model, b.passed, b.model) for a, b in pairs]
        )
        piece = pieces.on_trial(self.base.optional_pieces, self.base.trial_piece)
        assert piece is not None  # the run was refused at its start otherwise
        passed = sum(a.passed for a, _ in pairs)
        self.scored(
            piece,
            score,
            paired=controlled,
            evidence=(
                ModelPairedEvidence(
                    piece_id=pieces.stable_id(piece),
                    content_revision=pieces.content_hash(piece.content),
                    job_kind=pieces.JOB_KIND,
                    model=pairs[0][0].model,
                    study=str(self.base.run_id),
                    paired_cases=len(pairs),
                )
                if controlled
                else None
            ),
            model=pairs[0][0].model or "unrecorded",
            cost_per_success=(
                sum(a.cost_usd for a, _ in pairs) / passed if passed else 0.0
            ),
        )
        self.close(EnumRunOutcome.TRIAL_JUDGED)

    def on_arm(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        self.arms[f"{call.function}#{call.arm}"] = ModelArmResult(
            passed=all(r.passed for r in results.results),
            model=call.model,
            cost_usd=call.cost_usd,
        )
        self.report(call, results)
        if len(self.arms) == 2 * len(self.specs):
            self.judge_arms()

    # -- the rule ------------------------------------------------------------

    def ask_again(
        self, gate: ModelGateState, function: str, check: ModelDoneCheck
    ) -> None:
        self.put_gate(gate.model_copy(update={"status": EnumGateStatus.OPEN}))
        self.ask(
            function,
            ModelPendingCall(
                function=function,
                gate=_gate_key(gate.level, gate.item),
                asked_check=check.id,
            ),
            check,
            gate.errors.get(check.id, ""),
            [(a.body, a.error) for a in gate.failed_answers],
        )

    def stuck(self, gate: ModelGateState, function: str, test: str) -> None:
        self.close(
            EnumRunOutcome.STUCK,
            level=gate.level,
            item=gate.item,
            function=function,
            test=test,
            error=gate.errors.get(test, ""),
        )

    def repair_from_above(self, gate: ModelGateState) -> None:
        """A part or workflow fault: send one function a new test and see it fail there first."""
        checks = {c.id: c for c in self.level_checks(gate)}
        failing = [c for c in checks if c not in gate.passing]
        test = choose_failing_test(failing, gate.asked)
        check = checks[test]
        suspects = [
            check.function,
            *(c for c in self.specs[check.function].calls if c in self.specs),
        ]
        function = min(suspects, key=lambda name: gate.asked.get(f"fn:{name}", 0))
        if gate.tries >= self.base.limits.max_tries_without_progress:
            self.stuck(gate, function, test)
            return
        asked = dict(gate.asked)
        asked[test] = asked.get(test, 0) + 1
        asked[f"fn:{function}"] = asked.get(f"fn:{function}", 0) + 1
        self.put_gate(gate.model_copy(update={"asked": asked}))
        lower = [function]
        if gate.level is EnumGenerationLevel.WORKFLOW:
            # One level down is the part; its new test runs before the workflow is tested again.
            lower.append(_gate_key(EnumGenerationLevel.PART, self.part_of(function)))
        for item in lower:
            if check.id not in {c.id for c in self.added.get(item, ())}:
                self.added[item] = (*self.added.get(item, ()), check)
        self.origins[function] = ModelRepairOrigin(
            gate=_gate_key(gate.level, gate.item),
            check=check,
            previous_body=self.bodies[function],
        )
        self.ready.discard(function)
        self.candidates.pop(function, None)
        lone = self.gate(EnumGenerationLevel.FUNCTION, function)
        self.put_gate(
            lone.model_copy(
                update={
                    "status": EnumGateStatus.OPEN,
                    "passing": frozenset(c.id for c in self.specs[function].done),
                    "seen": frozenset(),
                    "tries": 0,
                    "failed_answers": (),
                }
            )
        )
        self.test_function(function, check.id, baseline=True)

    def judge(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        gate = self.gates.get(call.gate) or self.gate(
            EnumGenerationLevel(call.gate.split(":")[0]), call.gate.split(":", 1)[1]
        )
        failed_ids = {r.check_id for r in results.results if not r.passed}
        # A case that both passes and fails counts as failed.
        after = frozenset(r.check_id for r in results.results if r.passed) - failed_ids
        errors = {r.check_id: r.error for r in results.results if not r.passed}
        required = {r.check_id for r in results.results}
        asked = call.asked_check or None
        kept = keeps_answer(gate.passing, after, asked, gate.seen)
        first_of_level = (
            gate.level is not EnumGenerationLevel.FUNCTION and asked is None
        )
        tries = 0 if kept or first_of_level else gate.tries + 1
        update: dict[str, object] = {"seen": gate.seen | {after}, "tries": tries}
        if kept or first_of_level:
            update |= {"passing": after, "errors": errors}
        else:
            update["errors"] = {**gate.errors, **errors}
        failed_body = ""
        if gate.level is EnumGenerationLevel.FUNCTION:
            candidate = self.candidates.pop(call.function)
            if kept or required <= after:
                self.bodies[call.function] = candidate
            else:
                failed_body = candidate
        elif not kept and asked is not None:
            for function, origin in list(self.origins.items()):
                if origin.gate == call.gate:
                    failed_body = self.bodies[function]
                    self.bodies[function] = origin.previous_body
        if failed_body:
            error = errors.get(asked or "", "") or next(iter(errors.values()), "")
            update["failed_answers"] = (
                *gate.failed_answers,
                ModelFailedAnswer(body=failed_body, error=error),
            )[-2:]
        gate = gate.model_copy(update=update)
        self.put_gate(gate)
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=gate.level,
                item=gate.item,
                passed=tuple(sorted(after)),
                failed=tuple(sorted(errors)),
                kept=kept,
                tries=tries,
            )
        )
        if gate.level is not EnumGenerationLevel.FUNCTION:
            for function in [f for f, o in self.origins.items() if o.gate == call.gate]:
                del self.origins[function]
        if required <= after:
            self.passed(
                gate.model_copy(
                    update={"status": EnumGateStatus.PASSED, "passing": after}
                )
            )
        elif gate.level is not EnumGenerationLevel.FUNCTION:
            self.repair_from_above(gate)
        else:
            failing = sorted(required - gate.passing) or sorted(errors)
            test = choose_failing_test(failing, gate.asked)
            if tries >= self.base.limits.max_tries_without_progress:
                self.stuck(gate, call.function, test)
                return
            gate = gate.model_copy(
                update={"asked": {**gate.asked, test: gate.asked.get(test, 0) + 1}}
            )
            checks = (
                *self.specs[call.function].done,
                *self.added.get(call.function, ()),
            )
            self.ask_again(gate, call.function, next(c for c in checks if c.id == test))

    def passed(self, gate: ModelGateState) -> None:
        self.put_gate(gate)
        if gate.level is EnumGenerationLevel.FUNCTION:
            self.ready.add(gate.item)
            self.join_when_ready()
        elif (
            gate.level is EnumGenerationLevel.PART
            and _gate_key(EnumGenerationLevel.WORKFLOW, _WORKFLOW) in self.gates
        ):
            self.join_when_ready()
        elif gate.level is EnumGenerationLevel.PART and self.part_index + 1 < len(
            self.contract.parts
        ):
            self.part_index += 1
            self.start_part()
        elif gate.level is EnumGenerationLevel.PART:
            self.test_level(EnumGenerationLevel.WORKFLOW)
        else:
            self.close(EnumRunOutcome.WORKS)

    def join_when_ready(self) -> None:
        """Test the joined level only when every function of it passed alone and proved its checks."""
        parts = self.contract.parts[: self.part_index + 1]
        names = {f.name for part in parts for f in part.functions}
        if not names <= (self.ready & self.proven) or self.pending:
            return
        workflow = _gate_key(EnumGenerationLevel.WORKFLOW, _WORKFLOW)
        if workflow not in self.gates:
            self.test_level(EnumGenerationLevel.PART)
            return
        for part in parts:
            gate = self.gate(EnumGenerationLevel.PART, part.name)
            if not {c.id for c in self.level_checks(gate)} <= gate.passing:
                self.test_level(EnumGenerationLevel.PART, part.name)
                return
        self.test_level(EnumGenerationLevel.WORKFLOW)

    def unserved(self, call: ModelPendingCall, reason: str) -> None:
        level, item = call.gate.split(":", 1)
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=EnumGenerationLevel(level),
                item=item,
                tries=self.gate(EnumGenerationLevel(level), item).tries,
                unserved=reason,
            )
        )
        count = call.unserved_calls + 1
        if count >= self.base.limits.max_unserved_calls:
            self.close(
                EnumRunOutcome.UNSERVED,
                level=EnumGenerationLevel(level),
                item=item,
                function=call.function,
                error=reason,
            )
            return
        again = call.model_copy(update={"unserved_calls": count, "waiting_since": None})
        if call.delegation is not None:
            self.send_delegation(call.function, call.delegation.prompt, again)
        elif call.test_run is not None:
            correlation_id = self._next_id()
            request = call.test_run.model_copy(
                update={"correlation_id": correlation_id}
            )
            self.pending[str(correlation_id)] = again.model_copy(
                update={"test_run": request}
            )
            self.emissions.append(request)

    def on_tick(self, now: datetime) -> None:
        """Stamp the calls a tick sees first; end the wait of those past the stored time."""
        self.now = now
        limit = self.base.limits.max_call_wait_seconds
        to_stamp, expired = overdue_calls(
            {key: call.waiting_since for key, call in self.pending.items()}, now, limit
        )
        for key in to_stamp:
            self.pending[key] = self.pending[key].model_copy(
                update={"waiting_since": now}
            )
        for key in expired:
            if self.outcome is not None:
                return
            call = self.pending.pop(key)
            self.unserved(call, f"no answer within {limit} seconds")

    def on_answer(self, call: ModelPendingCall, result: ModelDelegationResult) -> None:
        # A refused answer (a quality veto too) is neither a try nor a kept answer.
        if result.failure_reason or not result.content.strip():
            self.unserved(
                call, result.failure_reason or "the call ended without an answer"
            )
            return
        body = render.extract_body(result.content, call.function)
        if call.arm:
            spec = self.specs[call.function]
            self.send_tests(
                call.model_copy(
                    update={
                        "delegation": None,
                        "model": result.model_used,
                        "cost_usd": result.cumulative_attempt_cost,
                        "unserved_calls": 0,
                        "waiting_since": None,
                    }
                ),
                EnumGenerationLevel.FUNCTION,
                call.function,
                render.lone_module_source(self.contract, call.function, body),
                spec.done,
                stand_ins=True,
            )
            return
        self.candidates[call.function] = body
        self.test_function(call.function, call.asked_check)

    def report(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        """The event of a verdict that judges no answer: imports, planted body or new lower test."""
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=EnumGenerationLevel.FUNCTION,
                item=_IMPORTS if call.imports else call.function,
                passed=tuple(sorted(r.check_id for r in results.results if r.passed)),
                failed=tuple(
                    sorted(r.check_id for r in results.results if not r.passed)
                ),
            )
        )

    def on_tests(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        unrun = results.unrun
        asked = set(call.test_run.check_ids) if call.test_run else set()
        if not unrun and {r.check_id for r in results.results} != asked:
            # A test left out of a verdict has not passed: the run of it is asked again.
            unrun = "the verdict does not cover exactly the tests asked for"
        if unrun:
            self.unserved(call, unrun)
            return
        if call.arm:
            self.on_arm(call, results)
            return
        if call.imports or call.proof or call.baseline:
            self.report(call, results)
        if call.imports:
            self.on_imports(results)
        elif call.proof:
            if all(r.passed for r in results.results):
                self.close(
                    EnumRunOutcome.REFUSED,
                    level=EnumGenerationLevel.FUNCTION,
                    item=call.function,
                    function=call.function,
                    error="its checks pass the planted wrong body",
                )
                return
            self.proven.add(call.function)
            self.join_when_ready()
        elif call.baseline:
            self.on_baseline(call, results)
        else:
            self.judge(call, results)

    def on_baseline(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> None:
        """The new lower test must fail on the present code before a repair is asked for."""
        origin = self.origins[call.function]
        errors = {r.check_id: r.error for r in results.results if not r.passed}
        above = self.gates[origin.gate]
        if origin.check.id in errors:
            lone = self.gate(EnumGenerationLevel.FUNCTION, call.function)
            lone = lone.model_copy(
                update={"errors": errors, "asked": {**lone.asked, origin.check.id: 1}}
            )
            self.ask_again(lone, call.function, origin.check)
            return
        del self.origins[call.function]
        self.added[call.function] = tuple(
            c for c in self.added[call.function] if c.id != origin.check.id
        )
        self.ready.add(call.function)
        above = above.model_copy(update={"tries": above.tries + 1})
        self.put_gate(above)
        self.repair_from_above(above)


class HandlerFunctionGenerationReducer:
    """The pure transition function of one generation run."""

    def handle(
        self, request: ModelGenerationReduceInput
    ) -> ModelGenerationReduceOutput:
        state, message = request.state, request.message
        policy = bind_selection_policy()
        if isinstance(message, ModelGenerationRunRequest):
            return self._start(state, message, request.limits, policy)
        if state is None or state.outcome is not None:
            return ModelGenerationReduceOutput(state=state, dropped="no open run")
        if isinstance(message, ModelRuntimeTick):
            waiting = _Run(state, policy)
            waiting.on_tick(message.now)
            return ModelGenerationReduceOutput(
                state=waiting.state(), emissions=tuple(waiting.emissions)
            )
        call = state.pending.get(str(message.correlation_id))
        if call is None:
            return ModelGenerationReduceOutput(state=state, dropped="not waited for")
        if isinstance(message, ModelTestRunCompleted):
            expected = call.test_run is not None
            if (
                not expected
                or message.run_id != state.run_id
                or message.contract_hash != state.contract_hash
            ):
                return ModelGenerationReduceOutput(
                    state=state, dropped="another contract or call"
                )
        elif call.delegation is None:
            return ModelGenerationReduceOutput(state=state, dropped="not a model call")
        run = _Run(state, policy)
        del run.pending[str(message.correlation_id)]
        if isinstance(message, ModelDelegationResult):
            run.on_answer(call, message)
        else:
            run.on_tests(call, message)
        return ModelGenerationReduceOutput(
            state=run.state(), emissions=tuple(run.emissions)
        )

    def _start(
        self,
        state: ModelGenerationState | None,
        message: ModelGenerationRunRequest,
        limits: ModelFunctionGenerationOverlay | None,
        policy: ProtocolSelectionPolicy,
    ) -> ModelGenerationReduceOutput:
        if state is not None:
            return ModelGenerationReduceOutput(
                state=state, dropped="run already started"
            )
        contract_hash = message.contract.digest()
        if limits is None:
            ended = ModelGenerationEnded(
                run_id=message.correlation_id,
                contract_hash=contract_hash,
                outcome=EnumRunOutcome.REFUSED,
                error="the stored limits of the run are unread in the settings store",
            )
            return ModelGenerationReduceOutput(state=None, emissions=(ended,))
        run = _Run(
            ModelGenerationState(
                source=message.source,
                optional_pieces=message.optional_pieces,
                stored_scores=message.stored_scores,
                model=message.model,
                trial_piece=message.trial_piece,
                run_id=message.correlation_id,
                contract=message.contract,
                contract_hash=contract_hash,
                emitted_at=message.emitted_at,
                limits=limits,
            ),
            policy,
        )
        refusal = pieces.without_source(message.source, message.optional_pieces)
        trial = pieces.on_trial(message.optional_pieces, message.trial_piece)
        if not refusal and message.trial_piece and trial is None:
            refusal = "the piece on trial is no optional piece of the run"
        if refusal:
            run.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=_IMPORTS,
                error=refusal,
            )
        elif gap := message.contract.call_without_value():
            run.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=gap[0],
                function=gap[0],
                error=gap[1],
            )
        elif message.contract.imports:
            run.check_imports()
        else:
            run.start_part()
        return ModelGenerationReduceOutput(
            state=run.state(), emissions=tuple(run.emissions)
        )


__all__ = ["HandlerFunctionGenerationReducer"]
