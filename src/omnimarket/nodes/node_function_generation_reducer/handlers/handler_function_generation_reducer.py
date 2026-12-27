# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationReducer: the pure rule of one generation run (OMN-28423).

Definition-B: ``handle`` takes a state and message, or a bus message whose row the runtime bound. No clock,
file or network.
Exemplar: ``node_code_eval_trial_reducer`` (stored state and one message give the next state and the emissions).

The same rule serves every level (the level is a field of a gate):

0. no model is asked before every function check of every part failed at its own assertion on a planted
   wrong version, and every closed list a rule names is one the question shows;
1. a part's functions are asked of a model all at once, each alone;
2. an answer is judged alone, its callees replaced by stand-ins; it joins only after it passed;
3. every function ready: the part is tested; every part passed: the workflow is tested;
4. a verdict is kept when more required tests pass, or as many with the asked test among them in a set not yet seen;
5. one failing test is asked about again, the least asked first; a fault found above the function level is first
   sent down as a new function test that fails on the present code;
6. tries without progress reaching the stored limit close the run as stuck;
7. a call that ended without an answer, or whose answer was refused, is no try: it is asked again until the
   stored limit of such calls, then the run closes as unserved;
8. every call has the stored time from the moment it left the loop: a tick that finds it past that, and a reply
   that arrives past it, end it as a call without an answer. The reducer reads no clock: the send time and
   the arrival time come with their events (OMN-28637). A call with no send time, stored before that or with
   its receipt still on the way, has the stored time from the first tick that saw it.

The reducer keeps one stored row per run: a bus message is applied to it by the rule above, the next
row is staged, and the returned state event names what to send; the runtime writes both together, so a
restart loses neither. A second row lists the open runs: a runtime tick names no run, so it is folded
into that row, which answers with one check-due event per open run.

The list is a shortcut and the stored run state the authority. Each tick also asks for one page of the stored
runs after the position that row keeps, and an open run the page holds and the list does not is listed again
(OMN-28637). A run id names one run with one contract: an admission that finds another under its key is
refused by name.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import ValidationError

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    OPEN_RUNS_KEY,
    STATE_VERSION,
    TYPE_CHECK,
    EnumCheckFailure,
    EnumGateStatus,
    EnumGenerationLevel,
    EnumRunOutcome,
    EnumRunPhase,
    ModelDoneCheck,
    ModelGateState,
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationCheckDue,
    ModelGenerationEnded,
    ModelGenerationOpenRunsFound,
    ModelGenerationPageDue,
    ModelGenerationReduceInput,
    ModelGenerationReduceOutput,
    ModelGenerationReplyArrived,
    ModelGenerationRow,
    ModelGenerationRunAdmitted,
    ModelGenerationRunRequest,
    ModelGenerationState,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationTick,
    ModelGenerationUnanswered,
    ModelGenerationVerdict,
    ModelTestRunCompleted,
    ModelTestRunRequest,
    ModelTypeIdentity,
    call_id,
    job_key_of,
    sources_digest,
)
from omnimarket.models.function_generation.model_messages import (
    EnumWholeAttempt,
    ModelFailedAnswer,
    ModelPendingCall,
    ModelRepairOrigin,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import frame, render
from omnimarket.nodes.node_function_generation_reducer.handlers.decisions import (
    choose_blame,
    choose_failing_test,
    forbidden_construct,
    keeps_answer,
    oscillates,
    overdue_calls,
    proven_by,
    ran_out,
    reaching,
    waits_for,
)

from ..state_codec import stage_row

_WORKFLOW = "workflow"
_IMPORTS = "imports"
_FRAME = "frame"
_CLOSED_LIST = "closed-list: "


def _gate_key(level: EnumGenerationLevel, item: str) -> str:
    return f"{level.value}:{item}"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _Run:
    """One transition: a mutable copy of the state and what it sends."""

    def __init__(self, state: ModelGenerationState) -> None:
        self.base = state
        self.contract = state.contract
        self.specs = state.contract.functions()
        self.part_index = state.part_index
        self.sent = state.sent
        self.records = state.records
        self.now = state.emitted_at
        self.bodies = dict(state.bodies)
        self.candidates = dict(state.candidates)
        self.ready = set(state.ready)
        self.refuted = set(state.refuted)
        self.unproven_joined = state.unproven_joined
        self.proven = set(state.proven)
        self.added = dict(state.added_checks)
        self.origins = dict(state.origins)
        self.gates = dict(state.gates)
        self.pending = dict(state.pending)
        self.outcome = state.outcome
        self.tries = state.tries
        self.tokens_in = state.tokens_in
        self.tokens_out = state.tokens_out
        self.whole_attempt = state.whole_attempt
        self.whole_gate = state.whole_gate
        self.whole_bodies = dict(state.whole_bodies)
        self.whole_failed = state.whole_failed
        self.type_tool = state.type_tool
        self.typed_artifact = state.typed_artifact
        self.emissions: list[
            ModelDelegationRequest
            | ModelTestRunRequest
            | ModelGenerationTaskRequested
            | ModelGenerationVerdict
            | ModelGenerationEnded
        ] = []

    def refuse_silent_wait(self, gate: str) -> None:
        """After every event: a run is closed, or some call of it is waited for."""
        if self.outcome is not None or self.pending:
            return
        level, item = gate.split(":", 1)
        self.close(
            EnumRunOutcome.STUCK,
            level=EnumGenerationLevel(level),
            item=item,
            error="no work was waiting for this open run",
        )

    def state(self) -> ModelGenerationState:
        phase = EnumRunPhase.BUILDING
        if self.outcome is not None:
            phase = EnumRunPhase.CLOSED
        elif self.pending and all(c.imports or c.proof for c in self.pending.values()):
            phase = EnumRunPhase.CHECKING
        return self.base.model_copy(
            update={
                "phase": phase,
                "part_index": self.part_index,
                "sent": self.sent,
                "records": self.records,
                "emitted_at": self.now,
                "bodies": self.bodies,
                "candidates": self.candidates,
                "ready": frozenset(self.ready),
                "proven": frozenset(self.proven),
                "refuted": frozenset(self.refuted),
                "unproven_joined": self.unproven_joined,
                "added_checks": self.added,
                "origins": self.origins,
                "gates": self.gates,
                "pending": self.pending,
                "outcome": self.outcome,
                "tries": self.tries,
                "tokens_in": self.tokens_in,
                "tokens_out": self.tokens_out,
                "whole_attempt": self.whole_attempt,
                "whole_gate": self.whole_gate,
                "whole_bodies": self.whole_bodies,
                "whole_failed": self.whole_failed,
                "type_tool": self.type_tool,
                "typed_artifact": self.typed_artifact,
            }
        )

    # -- sending -------------------------------------------------------------

    def _next_id(self) -> UUID:
        self.sent += 1
        return call_id(self.base.run_id, f"{self.base.contract_hash}:{self.sent}")

    def gate(self, level: EnumGenerationLevel, item: str) -> ModelGateState:
        key = _gate_key(level, item)
        return self.gates.get(key) or ModelGateState(level=level, item=item)

    def put_gate(self, gate: ModelGateState) -> None:
        self.gates[_gate_key(gate.level, gate.item)] = gate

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
        types: tuple[str, ...] = (),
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
            check_ids=(
                *(c.id for c in (*own, *down)),
                *((TYPE_CHECK,) if types else ()),
            ),
            type_sources=types,
        )
        self.pending[str(correlation_id)] = call.model_copy(
            update={"test_run": request}
        )
        self.emissions.append(request)

    def _joined_bodies(self, function: str) -> dict[str, str]:
        bodies = dict(self.bodies)
        if function in self.whole_bodies:
            return {**bodies, **self.whole_bodies}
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
        lines = dict.fromkeys(
            line for r in results.results for line in r.detail.splitlines()
        )
        self.records = tuple(x for x in lines if not x.startswith(_CLOSED_LIST))
        self.prove_first(
            tuple(x.removeprefix(_CLOSED_LIST) for x in lines if x not in self.records)
        )

    def unshown_list(self, found: tuple[str, ...] = ()) -> tuple[str, str] | None:
        """A closed list a rule names that no question would show."""
        shown = {r.split(" (enum): ")[0] for r in self.records if " (enum): " in r}
        texts = [("", self.contract.task)]
        texts += [(name, spec.rule()) for name, spec in self.specs.items()]
        for function, text in texts:
            # Every enum type an imported module holds, and every name of the enum form.
            listed = [n for n in found if re.search(rf"\b{re.escape(n)}\b", text)]
            for named in (*listed, *re.findall(r"\bEnum[A-Z][A-Za-z0-9_]*", text)):
                if named not in shown:
                    return function, named
        return None

    def first_checks(self, function: str) -> tuple[ModelDoneCheck, ...]:
        """The checks that can run before any model call: the function's own, and each joined or
        runtime check of a function that reaches no other function of the contract."""
        spec = self.specs[function]
        if any(c in self.specs and c != function for c in spec.calls):
            return spec.done
        levels = (*(p.level for p in self.contract.parts), self.contract.workflow)
        joined = (c for level in (*levels, self.contract.runtime) for c in level.done)
        return (*spec.done, *(c for c in joined if c.function == function))

    def prove_first(self, closed_lists: tuple[str, ...] = ()) -> None:
        """Before any model call: every function check is put to every planted wrong version."""
        if gap := self.unshown_list(closed_lists):
            self.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=gap[0] or _IMPORTS,
                function=gap[0],
                error=(
                    f"the closed list {gap[1]} is named, and no question shows it: "
                    "an import line must bring it in"
                ),
            )
            return
        frame_types: tuple[str, ...] = (
            self.base.frame_source,
            render.type_source(self.contract, {}),
        )
        runnable = {c.id for name in self.specs for c in self.first_checks(name)}
        self.unproven_joined = tuple(
            c.id for c in self.contract.checks() if c.id not in runnable
        )
        for name, spec in self.specs.items():
            for wrong in spec.wrong_versions():
                self.send_tests(
                    ModelPendingCall(
                        function=name,
                        gate=_gate_key(EnumGenerationLevel.FUNCTION, name),
                        proof=True,
                        frame=bool(frame_types),
                    ),
                    EnumGenerationLevel.FUNCTION,
                    name,
                    render.lone_module_source(self.contract, name, wrong),
                    self.first_checks(name),
                    stand_ins=True,
                    types=frame_types,
                )
                frame_types = ()

    def refused_frame(self, results: ModelTestRunCompleted) -> bool:
        """Whether the frame or its typed stand-ins fail the type check, closing the run if so."""
        result = next(r for r in results.results if r.check_id == TYPE_CHECK)
        if result.passed:
            return False
        self.close(
            EnumRunOutcome.REFUSED,
            level=EnumGenerationLevel.FUNCTION,
            item=_FRAME,
            test=TYPE_CHECK,
            error=f"the frame fails the strict type check: {result.error}",
        )
        return True

    def unjudged_types(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> str:
        """Why the type verdict judges nothing, or an empty text; the frame's fixes the tool."""
        assert call.test_run is not None
        if TYPE_CHECK not in call.test_run.check_ids:
            return ""
        result = next(r for r in results.results if r.check_id == TYPE_CHECK)
        try:
            identity = ModelTypeIdentity.model_validate_json(result.detail)
        except ValueError:
            return "the type verdict names no sources, settings and tool"
        if identity.sources != sources_digest(call.test_run.type_sources):
            return "the type verdict is of other sources"
        tool = f"{identity.settings} {identity.tool} {identity.modules}"
        if call.frame:
            self.type_tool = tool
        elif tool != self.type_tool:
            return "the type settings, tool or imported modules changed during the run"
        return ""

    def on_planted(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> None:
        """A wrong version ran; the first model call waits for all of them."""
        self.refuted |= {
            r.check_id
            for r in results.results
            if not r.passed and r.failure == EnumCheckFailure.ASSERTION
        }
        waiting = [c for c in self.pending.values() if c.proof]
        if any(c.function == call.function for c in waiting):
            return
        done = self.first_checks(call.function)
        if left := [c for c in done if c.id not in self.refuted]:
            test = left[0].id
            said = next((r.error for r in results.results if r.check_id == test), "")
            self.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=call.function,
                function=call.function,
                test=test,
                error=(
                    "a gap of the contract: no wrong body fails at the assertion of "
                    f"this check ({said or 'the wrong body passes it'})"
                ),
            )
        elif not waiting:
            self.start_part()

    def start_part(self) -> None:
        for spec in self.contract.parts[self.part_index].functions:
            self.send_delegation(
                spec.name,
                render.task_prompt(
                    self.contract, spec.name, self.bodies, records=self.records
                ),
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
            types=()
            if baseline
            else (render.type_source(self.contract, {function: body}),),
        )

    def level_checks(self, gate: ModelGateState) -> tuple[ModelDoneCheck, ...]:
        if gate.level is EnumGenerationLevel.WORKFLOW:
            return (*self.contract.workflow.done, *self.contract.runtime.done)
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
        asked = next(
            (
                o.check.id
                for o in self.origins.values()
                if o.gate == key and o.check.returns_type is None
            ),
            "",
        )
        self.send_tests(
            ModelPendingCall(gate=key, asked_check=asked),
            level,
            item,
            assembled := render.module_source(
                self.contract, self.bodies, list(self.specs)
            ),
            self.level_checks(gate),
            types=(assembled,),
        )

    # -- closing -------------------------------------------------------------

    def close(self, outcome: EnumRunOutcome, **named: object) -> None:
        if outcome is EnumRunOutcome.TESTS_PASSED:
            source = render.module_source(self.contract, self.bodies, list(self.specs))
            if _digest(source) != self.typed_artifact:
                outcome = EnumRunOutcome.UNSERVED
                named = {"error": "the assembled source was not type checked"}
        self.outcome = outcome
        self.pending = {}
        proof: dict[str, object] = {}
        if outcome is EnumRunOutcome.TESTS_PASSED:
            source = render.module_source(self.contract, self.bodies, list(self.specs))
            proof = {
                "module_source": source,
                "artifact_digest": _digest(source),
                "check_revision": self.check_revision(),
                "child_obligations": self.child_obligations(),
                "unproven_checks": tuple(
                    c for c in self.unproven_joined if c not in self.proven
                ),
            }
        self.emissions.append(
            ModelGenerationEnded.model_validate(
                {
                    "run_id": self.base.run_id,
                    "contract_hash": self.base.contract_hash,
                    "outcome": outcome,
                    "tries": self.tries,
                    "tokens_in": self.tokens_in,
                    "tokens_out": self.tokens_out,
                    "whole_attempt": self.whole_attempt,
                    **proof,
                    **named,
                }
            )
        )

    def check_revision(self) -> str:
        """The digest of every check the artifact was judged by, the added ones too."""
        checks = [*self.contract.checks()]
        for item in sorted(self.added):
            checks.extend(self.added[item])
        return _digest("\n".join(c.model_dump_json() for c in checks))

    def child_obligations(self) -> tuple[str, ...]:
        """What a runtime verdict answers for: every level below and each runtime check."""
        return (
            *(f"function:{name}" for name in self.specs),
            *(f"part:{part.name}" for part in self.contract.parts),
            _WORKFLOW,
            *(f"runtime:{check.id}" for check in self.contract.runtime.done),
        )

    # -- proof and dependants --------------------------------------------------

    def gate_checks(self, gate: ModelGateState) -> tuple[ModelDoneCheck, ...]:
        """The checks proven at this gate; a value check sent down is proven where it came from."""
        if gate.level is EnumGenerationLevel.FUNCTION:
            boundary = (
                c for c in self.added.get(gate.item, ()) if c.returns_type is not None
            )
            return (*self.specs[gate.item].done, *boundary)
        return self.level_checks(gate)

    def unproven(self, gate: ModelGateState) -> tuple[ModelDoneCheck, ...]:
        return tuple(c for c in self.gate_checks(gate) if c.id not in self.proven)

    def wrong_version(self, function: str, version: int) -> str:
        versions = self.specs[function].wrong_versions()
        return versions[min(version, len(versions) - 1)]

    def prove(self, gate: ModelGateState, version: int = 0) -> None:
        """Run a wrong body beside the passing one, against the checks not yet proven."""
        unproven = self.unproven(gate)
        # A boundary check asks only for a type: its wrong body returns none, in a run of its own.
        valued = tuple(c for c in unproven if c.returns_type is None)
        checks = valued or unproven
        wrong = {
            c.function: self.wrong_version(c.function, version)
            if valued
            else "return object()"
            for c in checks
        }
        key = _gate_key(gate.level, gate.item)
        if gate.level is EnumGenerationLevel.FUNCTION:
            function = gate.item
            module = render.lone_module_source(self.contract, function, wrong[function])
        else:
            function = ""
            module = render.module_source(
                self.contract, {**self.bodies, **wrong}, list(self.specs)
            )
        self.send_tests(
            ModelPendingCall(
                function=function, gate=key, confirm=True, version=version
            ),
            gate.level,
            gate.item,
            module,
            checks,
            stand_ins=gate.level is EnumGenerationLevel.FUNCTION,
        )

    def on_proof(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        gate = self.gates[call.gate]
        self.proven |= proven_by(
            gate.passing, {r.check_id: r.failure for r in results.results}
        )
        sent = {r.check_id for r in results.results}
        if left := [c for c in self.unproven(gate) if c.id in sent]:
            after = call.version + 1
            if any(
                c.returns_type is None
                and after < len(self.specs[c.function].wrong_versions())
                for c in left
            ):
                self.prove(gate, after)
                return
            check = left[0]
            said = next(r for r in results.results if r.check_id == check.id)
            self.close(
                EnumRunOutcome.REFUSED,
                level=gate.level,
                item=gate.item,
                function=check.function,
                test=check.id,
                error=(
                    "a gap of the contract: no wrong body fails at the assertion of "
                    f"this check ({said.error or 'the wrong body passes it'})"
                ),
            )
            return
        self.passed(gate)

    def stated_callees(self, checks: tuple[ModelDoneCheck, ...]) -> set[str]:
        return {call.function for c in checks for call in c.stated_calls()}

    def callees(self, function: str) -> set[str]:
        """Every function of the contract this one calls: declared, whether or not a check does."""
        spec = self.specs[function]
        called = self.stated_callees(spec.done) | set(spec.calls)
        return called & (self.specs.keys() - {function})

    def parts_reaching(self, function: str) -> list[str]:
        """Every tested part whose declared calls reach the function."""
        calls = {name: self.callees(name) for name in self.specs}
        reach = reaching(function, calls)
        found = []
        for part in self.contract.parts:
            if _gate_key(EnumGenerationLevel.PART, part.name) not in self.gates:
                continue
            names = {f.name for f in part.functions}
            names |= {c.function for c in part.level.done}
            if names & reach:
                found.append(part.name)
        return found

    def body_changed(self, function: str) -> None:
        """Every tested part whose stated calls reach the function is to be tested again."""
        for part in self.parts_reaching(function):
            key = _gate_key(EnumGenerationLevel.PART, part)
            self.put_gate(
                self.gates[key].model_copy(
                    update={"status": EnumGateStatus.OPEN, "passing": frozenset()}
                )
            )

    # -- the rule ------------------------------------------------------------

    def named_check(self, function: str, test: str) -> ModelDoneCheck | None:
        """The function's check of this id; None for the type check, which is no check of it."""
        if test == TYPE_CHECK:
            return None
        checks = (*self.specs[function].done, *self.added.get(function, ()))
        return next(c for c in checks if c.id == test)

    def ask_again(
        self, gate: ModelGateState, function: str, check: ModelDoneCheck | None
    ) -> None:
        test = check.id if check else TYPE_CHECK
        self.put_gate(gate.model_copy(update={"status": EnumGateStatus.OPEN}))
        self.send_delegation(
            function,
            render.task_prompt(
                self.contract,
                function,
                self.bodies,
                check,
                gate.errors.get(test, "") if check else "",
                [
                    (
                        a.body,
                        a.error if a.check_id == test else "a failing check",
                    )
                    for a in gate.failed_answers
                ],
                self.records,
                type_error="" if check else gate.errors.get(test, ""),
            ),
            ModelPendingCall(
                function=function,
                gate=_gate_key(gate.level, gate.item),
                asked_check=test,
            ),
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

    def blamed(
        self, gate: ModelGateState
    ) -> tuple[str, dict[str, tuple[str, str, int, str, dict[str, str]]]]:
        """The failing check to act on (or none) and what the trace recorded for each."""
        checks = {c.id: c for c in self.level_checks(gate)}
        found: dict[str, tuple[str, str, int, str, dict[str, str]]] = {}
        for check_id in (c for c in checks if c not in gate.passing):
            record = gate.blames.get(check_id)
            kind, name, depth, why, args = (
                json.loads(record)
                if record
                else ("unassigned", checks[check_id].function, 0, "", {})
            )
            found[check_id] = (kind, name, depth, why, args)
        order = list(self.specs)
        ranked = {
            c: (f[0], f[2], order.index(f[1]) if f[1] in order else len(order))
            for c, f in found.items()
        }
        return choose_blame(ranked, gate.asked), found

    def repair_from_above(self, gate: ModelGateState) -> None:
        """A part or workflow fault: send the function at fault a new test and see it fail there first.

        The level's test recorded the calls behind each failure. A helper that failed its own contract on
        them is repaired before any caller, a caller only when its helpers pass or it made no call, and what
        neither shows is unassigned: it ends the run with no model call.
        """
        checks = {c.id: c for c in self.level_checks(gate)}
        test, found = self.blamed(gate)
        if not test:
            test = sorted(found)[0]
            _, name, _, why, _ = found[test]
            self.close(
                EnumRunOutcome.UNASSIGNED,
                level=gate.level,
                item=gate.item,
                function=name,
                test=test,
                error=why or gate.errors.get(test, ""),
            )
            return
        kind, function, _, why, args = found[test]
        check = checks[test]
        if kind == "helper":
            try:
                check = self.boundary_check(check, function, args)
            except (ValueError, KeyError) as exc:
                self.close(
                    EnumRunOutcome.UNASSIGNED,
                    level=gate.level,
                    item=gate.item,
                    function=function,
                    test=test,
                    error=f"the recorded call is no typed input: {exc}",
                )
                return
        if gate.tries >= self.base.limits.max_tries_without_progress:
            self.stuck(gate, function, test)
            return
        asked = dict(gate.asked)
        asked[test] = asked.get(test, 0) + 1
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

    def boundary_check(
        self, above: ModelDoneCheck, helper: str, args: dict[str, str]
    ) -> ModelDoneCheck:
        """The new test of a helper: the exact inputs it was called with give a value of its type."""
        spec = self.specs[helper]
        return ModelDoneCheck.model_validate(
            {
                "id": f"at_{helper}_{above.id}",
                "function": helper,
                "requirements": [spec.requirements[0].number],
                "arguments": [
                    {
                        "name": p.name,
                        "value": {"type": p.type, "value": json.loads(args[p.name])},
                    }
                    for p in spec.parameters
                ],
                "returns_type": spec.result,
                "source": above.source,
            }
        )

    # -- the whole attempt ---------------------------------------------------

    def part_functions(self, part: str) -> list[str]:
        return [
            f.name for p in self.contract.parts if p.name == part for f in p.functions
        ]

    def goes_in_circles(self, gate: ModelGateState) -> bool:
        return (
            self.whole_attempt is EnumWholeAttempt.NOT_USED
            and gate.tries < self.base.limits.max_tries_without_progress
            and oscillates(gate.history)
        )

    def start_whole(self, gate: ModelGateState, function: str) -> None:
        """Ask once for every function of the part; the stored row keeps that it was asked."""
        names = self.part_functions(self.part_at_fault(gate, function))
        self.whole_attempt = EnumWholeAttempt.PENDING
        self.whole_gate = _gate_key(gate.level, gate.item)
        self.whole_failed = False
        # Calls still open for these functions are superseded; a late answer to one is dropped.
        self.pending = {
            key: call
            for key, call in self.pending.items()
            if call.proof or call.function not in names
        }
        for name in names:
            self.candidates.pop(name, None)
        failing = gate.history[-1].split("#", 1)[1]
        self.send_delegation(
            "",
            render.whole_prompt(
                self.contract, names, self.bodies, failing, self.records
            ),
            ModelPendingCall(gate=self.whole_gate, whole=True),
        )

    def part_at_fault(self, gate: ModelGateState, function: str = "") -> str:
        """The part of a gate; a workflow's is the part of its first failing check."""
        if gate.level is EnumGenerationLevel.PART:
            return gate.item
        if gate.level is EnumGenerationLevel.FUNCTION:
            return self.part_of(function or gate.item)
        failed = gate.history[-1].split("#", 1)[1].split(",")[0]
        check = next(c for c in self.level_checks(gate) if c.id == failed)
        return self.part_of(check.function)

    def whole_names(self) -> list[str]:
        return self.part_functions(self.part_at_fault(self.gates[self.whole_gate]))

    def on_whole_answer(self, content: str) -> None:
        """Every check of the part runs on the whole answer; a refused answer runs none."""
        names = self.whole_names()
        bodies = render.extract_bodies(content, names)
        if set(bodies) != set(names) or any(
            self.forbidden(name, body) for name, body in bodies.items()
        ):
            self.reject_whole()
            return
        self.whole_bodies = bodies
        for name in names:
            self.send_tests(
                ModelPendingCall(
                    function=name,
                    gate=_gate_key(EnumGenerationLevel.FUNCTION, name),
                    whole=True,
                ),
                EnumGenerationLevel.FUNCTION,
                name,
                render.lone_module_source(self.contract, name, bodies[name]),
                self.specs[name].done,
                self.added.get(name, ()),
                stand_ins=True,
                types=(render.type_source(self.contract, {name: bodies[name]}),),
            )

    def send_whole_level(self, level: EnumGenerationLevel, item: str) -> None:
        self.send_tests(
            ModelPendingCall(gate=_gate_key(level, item), whole=True),
            level,
            item,
            assembled := render.module_source(
                self.contract, {**self.bodies, **self.whole_bodies}, list(self.specs)
            ),
            self.level_checks(self.gate(level, item)),
            types=(assembled,),
        )

    def on_whole_tests(
        self, call: ModelPendingCall, results: ModelTestRunCompleted
    ) -> None:
        """The same ladder as single answers: functions, then the part, then the workflow."""
        self.whole_failed |= not all(r.passed for r in results.results)
        if call.gate.startswith(EnumGenerationLevel.WORKFLOW.value):
            assert call.test_run is not None
            if all(r.passed for r in results.results):
                self.typed_artifact = _digest(call.test_run.type_sources[0])
        if any(c.whole for c in self.pending.values()):
            return
        stage = EnumGenerationLevel(call.gate.split(":")[0])
        if self.whole_failed:
            self.reject_whole()
        elif stage is EnumGenerationLevel.FUNCTION:
            names = self.whole_names()
            own = self.part_of(names[0])
            reached = (p for name in names for p in self.parts_reaching(name))
            for part in dict.fromkeys((own, *reached)):
                self.send_whole_level(EnumGenerationLevel.PART, part)
        elif stage is EnumGenerationLevel.PART and self.whole_gate.startswith(
            EnumGenerationLevel.WORKFLOW.value
        ):
            self.send_whole_level(EnumGenerationLevel.WORKFLOW, _WORKFLOW)
        else:
            self.accept_whole()

    def accept_whole(self) -> None:
        bodies, self.whole_bodies = self.whole_bodies, {}
        self.whole_attempt = EnumWholeAttempt.CHANGED
        for name, body in bodies.items():
            changed = self.bodies.get(name) != body
            self.bodies[name] = body
            self.origins.pop(name, None)
            self.ready.discard(name)
            if changed:
                self.body_changed(name)
        part = self.part_of(next(iter(bodies)))
        key = _gate_key(EnumGenerationLevel.PART, part)
        if key in self.gates:
            self.put_gate(
                self.gates[key].model_copy(
                    update={"status": EnumGateStatus.OPEN, "passing": frozenset()}
                )
            )
        for name in bodies:
            lone = self.gate(EnumGenerationLevel.FUNCTION, name)
            self.passed(
                lone.model_copy(
                    update={
                        "status": EnumGateStatus.PASSED,
                        "passing": self.all_checks(name),
                    }
                )
            )

    def reject_whole(self) -> None:
        """The attempt counts as a try; repair of single functions goes on where it stood."""
        names = self.whole_names()
        self.whole_bodies = {}
        self.whole_attempt = EnumWholeAttempt.REJECTED
        gate = self.gates[self.whole_gate]
        gate = gate.model_copy(update={"tries": gate.tries + 1})
        self.put_gate(gate)
        failing = gate.history[-1].split("#", 1)[1].split(",")
        spent = (
            gate.level is EnumGenerationLevel.FUNCTION
            and gate.tries >= self.base.limits.max_tries_without_progress
        )
        # A run that ends here asks nothing more.
        for name in () if spent else names:
            # The function the gate itself asks about is taken up by the next step below.
            if _gate_key(EnumGenerationLevel.FUNCTION, name) != self.whole_gate:
                self.take_up(name)
        self.after_rejected(gate, failing)

    def take_up(self, function: str) -> None:
        """A function the whole request set aside and that is not ready gets its next step."""
        if function in self.ready or self.outcome is not None:
            return
        key = _gate_key(EnumGenerationLevel.FUNCTION, function)
        if function not in self.bodies:
            self.send_delegation(
                function,
                render.task_prompt(
                    self.contract, function, self.bodies, records=self.records
                ),
                ModelPendingCall(function=function, gate=key),
            )
            return
        lone = self.gate(EnumGenerationLevel.FUNCTION, function)
        failing = set(self.all_checks(function) - lone.passing)
        failing |= {TYPE_CHECK} & set(lone.errors)
        if not failing:
            self.passed(lone)
        elif lone.tries < self.base.limits.max_tries_without_progress:
            self.ask_next(lone, function, failing)
        else:
            self.stuck(lone, function, sorted(failing)[0])

    def after_rejected(self, gate: ModelGateState, failing: list[str]) -> None:
        """A rejected whole attempt, at any level: the next allowed step, or stuck and named."""
        function_level = gate.level is EnumGenerationLevel.FUNCTION
        if self.outcome is not None or (not function_level and self.pending):
            return
        if gate.tries < self.base.limits.max_tries_without_progress:
            if function_level:
                self.ask_next(gate, gate.item, set(failing))
                return
            if self.blamed(gate)[0]:
                self.repair_from_above(gate)
                return
        self.close(
            EnumRunOutcome.STUCK,
            level=gate.level,
            item=self.part_at_fault(gate),
            function=gate.item if function_level else "",
            test=failing[0],
            error=gate.errors.get(failing[0], ""),
        )

    def ask_next(self, gate: ModelGateState, function: str, failing: set[str]) -> None:
        test = choose_failing_test(sorted(failing), gate.asked)
        gate = gate.model_copy(
            update={"asked": {**gate.asked, test: gate.asked.get(test, 0) + 1}}
        )
        self.ask_again(gate, function, self.named_check(function, test))

    # -- form ----------------------------------------------------------------

    def forbidden(self, function: str, body: str) -> str:
        return forbidden_construct(
            body, function, self.specs[function].calls, list(self.specs)
        )

    def present_errors(
        self, gate: ModelGateState, function: str, refused: dict[str, str]
    ) -> dict[str, str]:
        """A refused answer's error never replaces the error of the code still shown."""
        if gate.level is EnumGenerationLevel.FUNCTION and function not in self.bodies:
            return {**gate.errors, **refused}
        return {**refused, **gate.errors}

    def refuse_form(self, call: ModelPendingCall, body: str, reason: str) -> None:
        """A construct the contract forbids is a try, and no test runs on it."""
        level, item = call.gate.split(":", 1)
        gate = self.gate(EnumGenerationLevel(level), item)
        test = call.asked_check or choose_failing_test(
            [c.id for c in self.specs[call.function].done], gate.asked
        )
        gate = gate.model_copy(
            update={
                "tries": gate.tries + 1,
                "errors": self.present_errors(gate, call.function, {test: reason}),
                "failed_answers": (
                    *gate.failed_answers,
                    ModelFailedAnswer(body=body, error=reason, check_id=test),
                )[-2:],
            }
        )
        self.put_gate(gate)
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=gate.level,
                item=gate.item,
                failed=(test,),
                tries=gate.tries,
            )
        )
        if gate.tries >= self.base.limits.max_tries_without_progress:
            self.stuck(gate, call.function, test)
            return
        # A level's own check is not one of the function's: the repair asks for it from where it was sent.
        if gate.level is EnumGenerationLevel.FUNCTION:
            self.ask_again(gate, call.function, self.named_check(call.function, test))

    def judge(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        gate = self.gates.get(call.gate) or self.gate(
            EnumGenerationLevel(call.gate.split(":")[0]), call.gate.split(":", 1)[1]
        )
        # The type check is an obligation of its own, never one more passing test.
        judged = [r for r in results.results if r.check_id != TYPE_CHECK]
        type_error = next(
            (
                r.error or "refused"
                for r in results.results
                if r.check_id == TYPE_CHECK and not r.passed
            ),
            "",
        )
        failed_ids = {r.check_id for r in judged if not r.passed}
        # A case that both passes and fails counts as failed.
        after = frozenset(r.check_id for r in judged if r.passed) - failed_ids
        errors = {r.check_id: r.error for r in judged if not r.passed}
        required = {r.check_id for r in judged}
        if type_error and gate.level is EnumGenerationLevel.FUNCTION:
            errors[TYPE_CHECK] = type_error
        asked = call.asked_check or None
        kept = keeps_answer(gate.passing, after, asked, gate.seen) or (
            asked == TYPE_CHECK and not type_error and len(after) >= len(gate.passing)
        )
        # A helper repaired for this level passed its own boundary test: it stays, whatever else fails.
        at_boundary = gate.level is not EnumGenerationLevel.FUNCTION and any(
            o.gate == call.gate and o.check.returns_type is not None
            for o in self.origins.values()
        )
        first_of_level = (
            gate.level is not EnumGenerationLevel.FUNCTION
            and asked is None
            and not at_boundary
        )
        tries = 0 if kept or first_of_level else gate.tries + 1
        entry = f"{','.join(sorted(required))}#{','.join(sorted(errors))}"
        update: dict[str, object] = {
            "seen": gate.seen | {after},
            "tries": tries,
            # Equal verdicts that follow each other are one step of the history.
            "history": gate.history
            if gate.history[-1:] == (entry,)
            else (*gate.history, entry)[-3:],
            "blames": {r.check_id: r.detail for r in judged if not r.passed},
        }
        if kept or first_of_level:
            update |= {"passing": after, "errors": errors}
        else:
            shown = errors
            # The refused answer's type error says nothing of the code still shown.
            if call.function in self.bodies:
                shown = {k: v for k, v in errors.items() if k != TYPE_CHECK}
            update["errors"] = self.present_errors(gate, call.function, shown)
        failed_body = ""
        if gate.level is EnumGenerationLevel.FUNCTION:
            candidate = self.candidates.pop(call.function)
            if kept or (required <= after and not type_error):
                changed = self.bodies.get(call.function, candidate) != candidate
                self.bodies[call.function] = candidate
                if changed:
                    self.body_changed(call.function)
            else:
                failed_body = candidate
        elif not kept and asked is not None:
            for function, origin in list(self.origins.items()):
                if origin.gate == call.gate:
                    failed_body = self.bodies[function]
                    self.bodies[function] = origin.previous_body
                    self.body_changed(function)
                    # What the rejected body showed goes with it.
                    update |= {"blames": gate.blames, "errors": gate.errors}
        if failed_body:
            owner = asked if asked in errors else next(iter(sorted(errors)), "")
            update["failed_answers"] = (
                *gate.failed_answers,
                ModelFailedAnswer(
                    body=failed_body, error=errors.get(owner, ""), check_id=owner
                ),
            )[-2:]
        # A level that had passed, was reopened by a repair and now fails.
        fell = (
            gate.level is not EnumGenerationLevel.FUNCTION
            and asked is None
            and not at_boundary
            and bool(gate.seen)
            and not gate.passing
            and not required <= after
        )
        if fell:
            update["asked"] = {**gate.asked, "fell": gate.asked.get("fell", 0) + 1}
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
        if (
            type_error
            and gate.level is not EnumGenerationLevel.FUNCTION
            and required <= after
        ):
            # Every function passed its own type check: no one function is at fault.
            self.close(
                EnumRunOutcome.UNASSIGNED,
                level=gate.level,
                item=gate.item,
                test=TYPE_CHECK,
                error=type_error,
            )
            return
        if gate.level is EnumGenerationLevel.WORKFLOW and not type_error:
            assert call.test_run is not None
            self.typed_artifact = _digest(call.test_run.type_sources[0])
        if required <= after and not type_error:
            self.passed(
                gate.model_copy(
                    update={"status": EnumGateStatus.PASSED, "passing": after}
                )
            )
        elif fell and gate.asked["fell"] >= self.base.limits.max_tries_without_progress:
            # Repairs that keep breaking each other's parts end here.
            test = sorted(errors)[0]
            function = next(c.function for c in self.level_checks(gate) if c.id == test)
            self.stuck(gate, function, test)
        elif gate.level is not EnumGenerationLevel.FUNCTION:
            if self.goes_in_circles(gate):
                self.start_whole(gate, "")
            else:
                self.repair_from_above(gate)
        else:
            failing = sorted(required - gate.passing) or sorted(errors)
            test = choose_failing_test(failing, gate.asked)
            if tries >= self.base.limits.max_tries_without_progress:
                self.stuck(gate, call.function, test)
                return
            if self.goes_in_circles(gate):
                self.start_whole(gate, call.function)
                return
            self.ask_next(gate, call.function, set(failing))

    def passed(self, gate: ModelGateState) -> None:
        self.put_gate(gate)
        # A wrong version already failed these before the first model call.
        self.proven |= {
            c.id
            for c in self.gate_checks(gate)
            if c.id in self.refuted and c.id in gate.passing
        }
        if self.unproven(gate):
            self.prove(gate)
        elif gate.level is EnumGenerationLevel.FUNCTION:
            self.ready.add(gate.item)
            self.join_when_ready()
        elif gate.level is EnumGenerationLevel.PART:
            self.join_when_ready()
        else:
            self.close(EnumRunOutcome.TESTS_PASSED)

    def all_checks(self, function: str) -> frozenset[str]:
        """Every check a ready function passed: its own and those sent down to it."""
        checks = (*self.specs[function].done, *self.added.get(function, ()))
        return frozenset(c.id for c in checks)

    def join_when_ready(self) -> None:
        """Test a joined level only when every function of it passed alone and every level below holds."""
        parts = self.contract.parts[: self.part_index + 1]
        names = [f.name for part in parts for f in part.functions]
        if not set(names) <= self.ready or self.pending:
            return
        # A row stored before checks were proven one by one has ready functions without proof.
        for name in names:
            lone = self.gate(EnumGenerationLevel.FUNCTION, name)
            if self.unproven(lone):
                self.ready.discard(name)
                self.passed(
                    lone.model_copy(
                        update={
                            "status": EnumGateStatus.PASSED,
                            "passing": self.all_checks(name),
                        }
                    )
                )
                return
        # A part is joined only after every part it calls into holds, whatever the listed order.
        holding = {part.name for part in parts if self.part_holds(part.name)}
        waits = self.part_waits()
        for part in parts:
            if part.name not in holding and waits[part.name] <= holding:
                self.test_level(EnumGenerationLevel.PART, part.name)
                return
        workflow = _gate_key(EnumGenerationLevel.WORKFLOW, _WORKFLOW)
        if workflow not in self.gates and self.part_index + 1 < len(
            self.contract.parts
        ):
            self.part_index += 1
            self.start_part()
            return
        self.test_level(EnumGenerationLevel.WORKFLOW)

    def part_holds(self, part: str) -> bool:
        gate = self.gate(EnumGenerationLevel.PART, part)
        checks = {c.id for c in self.level_checks(gate)}
        return (
            gate.status is EnumGateStatus.PASSED
            and checks <= gate.passing
            and not self.unproven(gate)
        )

    def part_waits(self) -> dict[str, frozenset[str]]:
        """The parts each part's functions and checks call into."""
        calls: dict[str, set[str]] = {}
        for part in self.contract.parts:
            used = {c.function for c in part.level.done}
            for function in part.functions:
                used |= self.callees(function.name)
            calls[part.name] = {self.part_of(name) for name in used} - {part.name}
        return waits_for(calls)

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
            others = ", ".join(f"{c.gate} {k}" for k, c in sorted(self.pending.items()))
            self.close(
                EnumRunOutcome.UNSERVED,
                level=EnumGenerationLevel(level),
                item=item,
                function=call.function,
                error=f"{reason}; calls cancelled: {others}" if others else reason,
            )
            return
        again = call.model_copy(
            update={"unserved_calls": count, "waiting_since": None, "sent_at": None}
        )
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
        """End the wait of the calls past the stored time; stamp those with no send time."""
        self.now = now
        limit = self.base.limits.max_call_wait_seconds
        to_stamp, expired = overdue_calls(
            {key: c.sent_at or c.waiting_since for key, c in self.pending.items()},
            now,
            limit,
        )
        for key in to_stamp:
            self.pending[key] = self.pending[key].model_copy(
                update={"waiting_since": now}
            )
        # A call with no tries left ends the run, so it comes before any other is sent again.
        last = self.base.limits.max_unserved_calls - 1
        run_out = [k for k in expired if self.pending[k].unserved_calls >= last]
        if run_out:
            expired = [min(run_out)]
        for key in expired:
            if self.outcome is not None:
                return
            call = self.pending.pop(key)
            self.unserved(call, f"no answer within {limit} seconds")

    def missed(self, call: ModelPendingCall, arrived_at: datetime | None) -> bool:
        """Whether a reply came after the deadline of its call, whatever any tick saw."""
        since = call.sent_at or call.waiting_since
        limit = self.base.limits.max_call_wait_seconds
        return bool(since and arrived_at and ran_out(since, arrived_at, limit))

    def on_answer(self, call: ModelPendingCall, result: ModelDelegationResult) -> None:
        self.tokens_in += result.prompt_tokens or 0
        self.tokens_out += result.completion_tokens or 0
        # A refused answer (a quality veto too) is neither a try nor a kept answer.
        if result.failure_reason or not result.content.strip():
            self.unserved(
                call, result.failure_reason or "the call ended without an answer"
            )
            return
        self.tries += 1
        if call.whole:
            self.on_whole_answer(result.content)
            return
        body = render.extract_body(result.content, call.function)
        if reason := self.forbidden(call.function, body):
            self.refuse_form(call, body, reason)
            return
        self.candidates[call.function] = body
        self.test_function(call.function, call.asked_check)

    def report(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        """The event of a verdict that judges no answer: imports, planted body or new lower test."""
        self.emissions.append(
            ModelGenerationVerdict(
                run_id=self.base.run_id,
                contract_hash=self.base.contract_hash,
                level=EnumGenerationLevel(call.gate.split(":")[0]),
                item=call.gate.split(":", 1)[1],
                passed=tuple(sorted(r.check_id for r in results.results if r.passed)),
                failed=tuple(
                    sorted(r.check_id for r in results.results if not r.passed)
                ),
            )
        )

    def on_tests(self, call: ModelPendingCall, results: ModelTestRunCompleted) -> None:
        unrun = results.unrun
        asked = sorted(call.test_run.check_ids) if call.test_run else []
        if not unrun and sorted(r.check_id for r in results.results) != asked:
            # A test left out or reported twice has not passed: the run of it is asked again.
            unrun = "the verdict does not cover exactly the tests asked for"
        unrun = unrun or self.unjudged_types(call, results)
        if unrun:
            self.unserved(call, unrun)
            return
        if call.frame:
            if self.refused_frame(results):
                return
            results = results.model_copy(
                update={
                    "results": tuple(
                        r for r in results.results if r.check_id != TYPE_CHECK
                    )
                }
            )
        if call.imports or call.proof or call.confirm or call.baseline:
            self.report(call, results)
        if call.whole:
            self.on_whole_tests(call, results)
        elif call.imports:
            self.on_imports(results)
        elif call.confirm:
            self.on_proof(call, results)
        elif call.proof:
            self.on_planted(call, results)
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


_OPEN = "OPEN"
#: The runtime's sweeps leave a row in this state alone.
_CLOSED = "COMPLETED"

_Message = (
    ModelGenerationRunAdmitted
    | ModelGenerationAnswered
    | ModelGenerationUnanswered
    | ModelTestRunCompleted
    | ModelGenerationCheckDue
    | ModelGenerationTick
    | ModelGenerationStateReduced
    | ModelGenerationOpenRunsFound
    | ModelGenerationCallSent
    | ModelGenerationReplyArrived
)


def _clash(run_id: UUID, contract_hash: str, asked: ModelGenerationRunRequest) -> str:
    """Why this admission is not the run stored under its key, or an empty text for a repeat."""
    if asked.correlation_id != run_id:
        return f"the key of this run id is held by another run, {run_id}"
    if contract_hash and asked.contract.digest() != contract_hash:
        return (
            f"run {run_id} is stored with another contract, of digest {contract_hash}"
        )
    return ""


def _refusal(asked: ModelGenerationRunRequest, reason: str) -> ModelGenerationEnded:
    return ModelGenerationEnded(
        run_id=asked.correlation_id,
        contract_hash=asked.contract.digest(),
        outcome=EnumRunOutcome.REFUSED,
        error=reason,
    )


class _Unread(NamedTuple):
    """A stored run this code cannot read: what its envelope says, and why."""

    tenant_id: str
    closed: bool
    run: dict[str, object]
    reason: str


def _unread_reason(run: dict[str, object], error: ValidationError) -> str:
    """The version first: it says why the rest does not read."""
    version = run.get("state_version")
    if version is None:
        return "the stored state carries no version"
    if version != STATE_VERSION:
        return f"the stored state has version {version}, not {STATE_VERSION}"
    phase = run.get("phase")
    if phase not in (None, *EnumRunPhase):
        return f"the stored phase {phase!r} is not known"
    first = error.errors()[0]
    where = ".".join(str(part) for part in first["loc"])
    return f"the stored state cannot be read: {where}: {first['msg']}"


def _stored(key: str) -> ModelGenerationRow | _Unread | None:
    rows = CONTEXTVAR_STATE_IO_ROWS.get()
    if rows is None:
        raise RuntimeError("state_io rows are not bound for this dispatch")
    payload = rows.get(key, (None, 0))[0]
    if payload is None:
        return None
    try:
        return ModelGenerationRow.model_validate_json(payload)
    except ValidationError as exc:
        data = json.loads(payload)
        run = data.get("run")
        if not isinstance(run, dict):
            # No run to end: the list of open runs keeps what this code knows of it.
            known = ModelGenerationRow.model_fields
            return ModelGenerationRow.model_validate_json(
                json.dumps({k: v for k, v in data.items() if k in known})
            )
        return _Unread(
            tenant_id=str(data.get("tenant_id", "")),
            closed=data.get("state") == _CLOSED or run.get("outcome") is not None,
            run=run,
            reason=_unread_reason(run, exc),
        )


def _changed(before: ModelGenerationState | None, after: ModelGenerationState) -> bool:
    """A tick that stamps and ends nothing moves only the time seen, and is not stored."""
    return before is None or after != before.model_copy(
        update={"emitted_at": after.emitted_at}
    )


class HandlerFunctionGenerationReducer:
    """The reducer of one generation run: the pure rule, and its fold over the stored row."""

    def _transition(
        self, request: ModelGenerationReduceInput
    ) -> ModelGenerationReduceOutput:
        state, message = request.state, request.message
        if state is not None and state.outcome is None and (reason := state.distrust()):
            return self._refuse_stored(state, reason)
        if isinstance(message, ModelGenerationRunRequest):
            return self._start(state, message, request.limits)
        if state is None or state.outcome is not None:
            return ModelGenerationReduceOutput(state=state, dropped="no open run")
        if isinstance(message, ModelRuntimeTick | ModelGenerationCheckDue):
            if message.now < state.emitted_at:
                return ModelGenerationReduceOutput(state=state, dropped="an old tick")
            if (
                isinstance(message, ModelGenerationCheckDue)
                and message.run_id != state.run_id
            ):
                return ModelGenerationReduceOutput(state=state, dropped="another run")
            waiting = _Run(state)
            waiting.on_tick(message.now)
            gates = [c.gate for c in state.pending.values()]
            waiting.refuse_silent_wait(gates[0] if gates else "workflow:workflow")
            return ModelGenerationReduceOutput(
                state=waiting.state(), emissions=tuple(waiting.emissions)
            )
        if isinstance(message, ModelGenerationCallSent):
            return self._sent(state, message)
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
            assert call.test_run is not None
            if message.request_digest != call.test_run.digest():
                return ModelGenerationReduceOutput(
                    state=state, dropped="not the request that was sent"
                )
        elif call.delegation is None:
            return ModelGenerationReduceOutput(state=state, dropped="not a model call")
        run = _Run(state)
        del run.pending[str(message.correlation_id)]
        if run.missed(call, request.arrived_at):
            if isinstance(message, ModelDelegationResult):
                run.tokens_in += message.prompt_tokens or 0
                run.tokens_out += message.completion_tokens or 0
            limit = state.limits.max_call_wait_seconds
            run.unserved(call, f"no answer within {limit} seconds")
        elif isinstance(message, ModelDelegationResult):
            run.on_answer(call, message)
        else:
            run.on_tests(call, message)
        run.refuse_silent_wait(call.gate)
        return ModelGenerationReduceOutput(
            state=run.state(), emissions=tuple(run.emissions)
        )

    def _sent(
        self, state: ModelGenerationState, receipt: ModelGenerationCallSent
    ) -> ModelGenerationReduceOutput:
        """Keep the first send time of a call: a repeated receipt moves no deadline."""
        key = str(receipt.call_id)
        call = state.pending.get(key)
        if receipt.run_id != state.run_id or call is None or call.sent_at:
            return ModelGenerationReduceOutput(state=state, dropped="no call to time")
        pending = {
            **state.pending,
            key: call.model_copy(update={"sent_at": receipt.sent_at}),
        }
        return ModelGenerationReduceOutput(
            state=state.model_copy(update={"pending": pending})
        )

    def _refuse_stored(
        self, state: ModelGenerationState, reason: str
    ) -> ModelGenerationReduceOutput:
        """End a state that cannot be trusted, once: nothing is sent and nothing pending consumed."""
        waiting = ", ".join(sorted(state.pending)) or "none"
        ended = ModelGenerationEnded(
            run_id=state.run_id,
            contract_hash=state.contract_hash,
            outcome=EnumRunOutcome.REFUSED,
            error=f"{reason}; calls still pending and not consumed: {waiting}",
            tries=state.tries,
            tokens_in=state.tokens_in,
            tokens_out=state.tokens_out,
            whole_attempt=state.whole_attempt,
        )
        closed = state.model_copy(
            update={"outcome": EnumRunOutcome.REFUSED, "phase": EnumRunPhase.CLOSED}
        )
        return ModelGenerationReduceOutput(state=closed, emissions=(ended,))

    def _start(
        self,
        state: ModelGenerationState | None,
        message: ModelGenerationRunRequest,
        limits: ModelFunctionGenerationOverlay | None,
    ) -> ModelGenerationReduceOutput:
        if state is not None:
            # The digest of a state this code does not trust is not comparable; its run id is.
            stored = "" if state.distrust() else state.contract_hash
            if reason := _clash(state.run_id, stored, message):
                return ModelGenerationReduceOutput(
                    state=state, emissions=(_refusal(message, reason),)
                )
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
                state_version=STATE_VERSION,
                phase=EnumRunPhase.CHECKING,
                run_id=message.correlation_id,
                contract=message.contract,
                contract_hash=contract_hash,
                emitted_at=message.emitted_at,
                limits=limits,
                frame_source=message.frame_source,
            )
        )
        if gap := message.contract.call_without_value():
            run.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=gap[0],
                function=gap[0],
                error=gap[1],
            )
        elif (unpinned := frame.refusal(message.contract, message.frame_source))[1]:
            run.close(
                EnumRunOutcome.REFUSED,
                level=EnumGenerationLevel.FUNCTION,
                item=unpinned[0] or _FRAME,
                function=unpinned[0],
                error=unpinned[1],
            )
        elif message.contract.imports:
            run.check_imports()
        else:
            run.prove_first()
        return ModelGenerationReduceOutput(
            state=run.state(), emissions=tuple(run.emissions)
        )

    def handle(
        self, request: ModelGenerationReduceInput | _Message
    ) -> (
        ModelGenerationReduceOutput
        | ModelGenerationStateReduced
        | list[ModelGenerationCheckDue | ModelGenerationPageDue]
        | None
    ):
        """A state and message give the rule's output; a bus message is applied to its stored row."""
        if isinstance(request, ModelGenerationReduceInput):
            return self._transition(request)
        row = _stored(request.job_key)
        if isinstance(row, _Unread):
            return self._end_unread(row, request)
        if isinstance(request, ModelGenerationTick):
            return [
                *(
                    ModelGenerationCheckDue(run_id=run_id, now=request.now)
                    for run_id in (row.open_runs if row else ())
                ),
                ModelGenerationPageDue(after=row.page_after if row else ""),
            ]
        if isinstance(request, ModelGenerationOpenRunsFound):
            self._list_found(row, request)
            return None
        if isinstance(request, ModelGenerationStateReduced):
            self._list_run(row, request.run_id, request.open)
            return None
        if row and row.refused and isinstance(request, ModelGenerationRunAdmitted):
            # Its end is told: the same answer again, and nothing starts under this run id.
            asked = request.request
            reason = _clash(row.refused.run_id, row.refused.contract_hash, asked)
            ended = _refusal(asked, reason) if reason else row.refused
            return ModelGenerationStateReduced(
                run_id=ended.run_id, open=False, emissions=(ended,)
            )
        if row is not None and row.unread_run:
            # Ended once already; a tick only takes it off the list of open runs.
            if isinstance(request, ModelGenerationCheckDue):
                return ModelGenerationStateReduced(run_id=request.run_id, open=False)
            if isinstance(request, ModelGenerationRunAdmitted):
                return self._refuse_other(json.loads(row.unread_run), request)
            return None
        return self._fold(row, request)

    def _refuse_other(
        self, run: dict[str, object], request: ModelGenerationRunAdmitted
    ) -> ModelGenerationStateReduced | None:
        """Refuse an admission that is not the stored run; None for a repeat of it."""
        # The digest of a run this code cannot read is not comparable; its id is.
        reason = _clash(UUID(str(run["run_id"])), "", request.request)
        if not reason:
            return None
        ended = _refusal(request.request, reason)
        return ModelGenerationStateReduced(
            run_id=ended.run_id, open=False, emissions=(ended,)
        )

    def _end_unread(
        self, row: _Unread, request: _Message
    ) -> ModelGenerationStateReduced | None:
        """End a stored run that cannot be read, once: nothing is sent and nothing consumed."""
        run = row.run
        if isinstance(request, ModelGenerationRunAdmitted) and (
            other := self._refuse_other(run, request)
        ):
            return other
        run_id = UUID(str(run["run_id"]))
        if row.closed:
            if isinstance(request, ModelGenerationCheckDue):
                return ModelGenerationStateReduced(run_id=run_id, open=False)
            return None
        pending = run.get("pending")
        waiting = ", ".join(sorted(pending)) if isinstance(pending, dict) else ""
        counted = ("tries", "tokens_in", "tokens_out")
        ended = ModelGenerationEnded.model_validate(
            {
                "run_id": run_id,
                "contract_hash": str(run.get("contract_hash", "")),
                "outcome": EnumRunOutcome.REFUSED,
                "error": (
                    f"{row.reason}; calls still pending and not consumed: "
                    f"{waiting or 'none'}"
                ),
                **{k: run[k] for k in counted if isinstance(run.get(k), int)},
            }
        )
        stage_row(
            ModelGenerationRow(
                job_key=job_key_of(run_id),
                tenant_id=row.tenant_id,
                state=_CLOSED,
                unread_run=json.dumps(run),
            )
        )
        return ModelGenerationStateReduced(
            run_id=run_id, open=False, emissions=(ended,)
        )

    def _list_run(
        self, row: ModelGenerationRow | None, run_id: UUID, is_open: bool
    ) -> None:
        listed = set(row.open_runs) if row else set()
        wanted = listed | {run_id} if is_open else listed - {run_id}
        if wanted != listed:
            stage_row(
                ModelGenerationRow(
                    job_key=OPEN_RUNS_KEY,
                    state=_CLOSED,
                    open_runs=tuple(sorted(wanted)),
                    page_after=row.page_after if row else "",
                )
            )

    def _list_found(
        self, row: ModelGenerationRow | None, found: ModelGenerationOpenRunsFound
    ) -> None:
        """List the open runs a page holds, and keep where the next page starts.

        A run that ended since the page was read is listed for one more tick, whose check-due finds it
        closed and takes it off; its state is not touched.
        """
        listed = set(row.open_runs) if row else set()
        position = row.page_after if row else ""
        wanted = listed | set(found.run_ids)
        if found.unread or (wanted == listed and found.next_after == position):
            return
        stage_row(
            ModelGenerationRow(
                job_key=OPEN_RUNS_KEY,
                state=_CLOSED,
                open_runs=tuple(sorted(wanted)),
                page_after=found.next_after,
            )
        )

    def _fold(
        self,
        row: ModelGenerationRow | None,
        request: ModelGenerationRunAdmitted
        | ModelGenerationAnswered
        | ModelGenerationUnanswered
        | ModelTestRunCompleted
        | ModelGenerationCheckDue
        | ModelGenerationCallSent
        | ModelGenerationReplyArrived,
    ) -> ModelGenerationStateReduced | None:
        before = row.run if row else None
        limits = arrived_at = None
        message: (
            ModelGenerationRunRequest
            | ModelGenerationAnswered
            | ModelGenerationUnanswered
            | ModelTestRunCompleted
            | ModelGenerationCheckDue
            | ModelGenerationCallSent
        )
        if isinstance(request, ModelGenerationRunAdmitted):
            message, limits = request.request, request.limits
        elif isinstance(request, ModelGenerationReplyArrived):
            message, arrived_at = request.reply, request.arrived_at
        else:
            message = request
        out = self._transition(
            ModelGenerationReduceInput(
                state=before, message=message, limits=limits, arrived_at=arrived_at
            )
        )
        after = out.state
        if (
            isinstance(request, ModelGenerationCheckDue)
            and out.dropped
            and (before is None or before.outcome is not None)
        ):
            # The list still names a run that has ended: take it off.
            return ModelGenerationStateReduced(run_id=request.run_id, open=False)
        if after is not None and not out.dropped and _changed(before, after):
            stage_row(
                ModelGenerationRow(
                    job_key=request.job_key,
                    state=_OPEN if after.outcome is None else _CLOSED,
                    run=after,
                )
            )
        if after is None and isinstance(request, ModelGenerationRunAdmitted):
            # A run refused before it has a state: its end is kept before it is told.
            for ended in out.emissions:
                if isinstance(ended, ModelGenerationEnded):
                    stage_row(
                        ModelGenerationRow(
                            job_key=request.job_key, state=_CLOSED, refused=ended
                        )
                    )
        if not out.emissions:
            return None
        # An admission is answered under its own run id, which a refused one does not share with the row.
        if isinstance(request, ModelGenerationRunAdmitted):
            run_id = request.request.correlation_id
        elif after is not None:
            run_id = after.run_id
        else:
            return None
        return ModelGenerationStateReduced(
            run_id=run_id,
            open=after is not None and after.outcome is None and after.run_id == run_id,
            emissions=out.emissions,
        )


__all__ = ["HandlerFunctionGenerationReducer"]
