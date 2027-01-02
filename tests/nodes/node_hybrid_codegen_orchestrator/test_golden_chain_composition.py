# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real-handler golden chain for the codegen factory (OMN-14608 / OMN-14403 G1).

This drives the WHOLE factory over a real in-memory event bus with the REAL
downstream handlers. Every leg is a genuine node handler subscribed to its
contract-declared topic:

  * orchestrator       HandlerHybridCodegenOrchestrator (sequences over the bus)
  * llm effect         HandlerLlmCodegen (real handler, inference adapter PINNED
                       to a deterministic stub — §4: never assert determinism
                       across the LLM hop, only downstream of it)
  * validator          HandlerGeneratedCodeValidator  (REAL ast validation)
  * mypy effect        HandlerMypyCheck               (REAL mypy subprocess)
  * contract serialize HandlerContractSerialize       (REAL serializer)
  * outcome reducer    HandlerCodegenOutcomeReducer   (REAL join: raw verdict +
                       retained state -> the state-carrying *Outcome event)
  * file writer        HandlerCodegenFileWriter       (REAL disk write)

What this REPLACES (the OMN-14208 failure mode, deleted here): the previous
version's ``_DownstreamHarness`` hand-rolled the missing outcome reducer AND
faked three of six legs — ``_double_validate`` reimplemented validation, and the
type-check/serialize legs were synthesized (``success=True`` hardcoded, contract
YAML fabricated). Those three legs never called the real handlers: individually
green, silent runtime no-op. The reducer that harness impersonated is now a
registered production node (``node_codegen_outcome_reducer``), and this test
drives the real validator/mypy/serialize handlers over the actual pub/sub seam.

RED-then-GREEN discrimination (each case produces an outcome the OLD fakes could
NOT): ``test_stub_source_rejected_by_real_validator`` feeds source the old
``_double_validate`` would have PASSED (it parses and defines the class) but the
REAL validator rejects (stub body); ``test_type_error_rejected_by_real_mypy``
feeds source that passes validation but fails REAL mypy, which the old hardcoded
``success=True`` leg could never surface. proof_class: replay-proven.
"""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import BaseModel

from omnimarket.codegen.models import (
    EnumCodegenStatus,
    ModelCodegenCompleted,
    ModelCodegenHandlerTestCommand,
    ModelCodegenHandlerTestResult,
    ModelCodegenSerializeOutcome,
    ModelCodegenTypecheckOutcome,
    ModelCodegenValidationOutcome,
    ModelFileWriteCommand,
    ModelGeneratedCodeValidation,
    ModelLlmGenerateCommand,
    ModelLlmGenerateResult,
    ModelMypyCheckResult,
)
from omnimarket.contract_assembly.models import (
    EnumLintStatus,
    ModelContractAssemblyRequest,
    ModelContractDocument,
)
from omnimarket.models.codegen_file_write.model_file_write_result import (
    ModelFileWriteResult,
)
from omnimarket.models.model_codegen_spec import ModelCodegenSpec
from omnimarket.nodes.node_codegen_file_writer_effect.handlers.handler_codegen_file_writer import (
    HandlerCodegenFileWriter,
)
from omnimarket.nodes.node_codegen_handler_test_effect.handlers.handler_codegen_handler_test import (
    HandlerCodegenHandlerTest,
)
from omnimarket.nodes.node_codegen_outcome_reducer.handlers.handler_codegen_outcome_reducer import (
    HandlerCodegenOutcomeReducer,
)
from omnimarket.nodes.node_contract_serialize_compute.handlers.handler_contract_serialize import (
    HandlerContractSerialize,
)
from omnimarket.nodes.node_generated_code_validator.handlers.handler_generated_code_validator import (
    HandlerGeneratedCodeValidator,
)
from omnimarket.nodes.node_generated_code_validator.models.model_generated_code_validator_request import (
    ModelGeneratedCodeValidatorRequest,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.handler_hybrid_codegen_orchestrator import (
    HandlerHybridCodegenOrchestrator,
)
from omnimarket.nodes.node_hybrid_codegen_orchestrator.handlers.program_structure import (
    render_decision_frame,
)
from omnimarket.nodes.node_llm_codegen_effect.handlers.decision_join import (
    join_answer,
)
from omnimarket.nodes.node_llm_codegen_effect.handlers.handler_llm_codegen import (
    HandlerLlmCodegen,
)
from omnimarket.nodes.node_mypy_check_effect.handlers.handler_mypy_check import (
    HandlerMypyCheck,
)
from omnimarket.nodes.node_mypy_check_effect.models.model_mypy_check_request import (
    ModelMypyCheckRequest,
)

# Topic constants (mirror the orchestrator + effect + reducer contracts).
_T_START = "onex.cmd.omnimarket.hybrid-codegen-start.v1"
_T_LLM_GENERATE = "onex.cmd.omnimarket.codegen-llm-generate.v1"
_T_LLM_GENERATED = "onex.evt.omnimarket.codegen-llm-generated.v1"
_T_VALIDATE = "onex.cmd.omnimarket.generated-code-validation-requested.v1"
_T_VALIDATION_COMPLETED = "onex.evt.omnimarket.generated-code-validation-completed.v1"
_T_VALIDATION_OUTCOME = "onex.evt.omnimarket.codegen-validation-outcome.v1"
_T_TYPECHECK = "onex.cmd.omnimarket.mypy-check-requested.v1"
_T_TYPECHECK_COMPLETED = "onex.evt.omnimarket.mypy-check-completed.v1"
_T_TYPECHECK_OUTCOME = "onex.evt.omnimarket.codegen-typecheck-outcome.v1"
_T_SERIALIZE = "onex.cmd.omnimarket.contract-serialize-requested.v1"
_T_SERIALIZE_COMPLETED = "onex.evt.omnimarket.contract-serialize-completed.v1"
_T_SERIALIZE_OUTCOME = "onex.evt.omnimarket.codegen-serialize-outcome.v1"
_T_HANDLER_TEST = "onex.cmd.omnimarket.codegen-handler-test-requested.v1"
_T_HANDLER_TEST_COMPLETED = "onex.evt.omnimarket.codegen-handler-test-completed.v1"
_T_FILE_WRITE = "onex.cmd.omnimarket.codegen-file-write.v1"
_T_FILES_WRITTEN = "onex.evt.omnimarket.codegen-files-written.v1"
_T_COMPLETED = "onex.evt.omnimarket.hybrid-codegen-completed.v1"

_ORCHESTRATOR_SUBSCRIBE = (
    _T_START,
    _T_LLM_GENERATED,
    _T_VALIDATION_OUTCOME,
    _T_TYPECHECK_OUTCOME,
    _T_SERIALIZE_OUTCOME,
    _T_HANDLER_TEST_COMPLETED,
    _T_FILES_WRITTEN,
)

# def-B seam (OMN-14355/§6ii): the runtime validates each subscribe topic's wire
# payload into the contract's per-topic event_model before calling handle(request),
# and resolves each emitted model's publish topic from published_events. This
# harness replicates BOTH so it drives the real def-B contract, not the old
# envelope.event_type switch.
_CONTRACT_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_hybrid_codegen_orchestrator"
    / "contract.yaml"
)
_PUBLISHED = {
    e["event_type"]: e["topic"]
    for e in yaml.safe_load(_CONTRACT_PATH.read_text())["published_events"]
}
_TOPIC_TO_INPUT_MODEL: dict[str, type[BaseModel]] = {
    _T_START: ModelCodegenSpec,
    _T_LLM_GENERATED: ModelLlmGenerateResult,
    _T_VALIDATION_OUTCOME: ModelCodegenValidationOutcome,
    _T_TYPECHECK_OUTCOME: ModelCodegenTypecheckOutcome,
    _T_SERIALIZE_OUTCOME: ModelCodegenSerializeOutcome,
    _T_HANDLER_TEST_COMPLETED: ModelCodegenHandlerTestResult,
    _T_FILES_WRITTEN: ModelFileWriteResult,
}


def _resolve_emit_topic(model: BaseModel) -> str:
    return _PUBLISHED[type(model).__name__.removeprefix("Model")]


# The reducer emits one of three outcome types; each routes to its own topic.
_OUTCOME_TOPIC: dict[type[BaseModel], str] = {
    ModelCodegenValidationOutcome: _T_VALIDATION_OUTCOME,
    ModelCodegenTypecheckOutcome: _T_TYPECHECK_OUTCOME,
    ModelCodegenSerializeOutcome: _T_SERIALIZE_OUTCOME,
}

_SIGNATURE = (
    "def decide(request: ModelNodeGreeterComputeRequest)"
    " -> ModelNodeGreeterComputeResult:\n"
)
# A clean decision that passes BOTH the real validator and real mypy.
_GENERATED_NODE_SOURCE = (
    _SIGNATURE
    + '    return ModelNodeGreeterComputeResult(greeting=f"hello {request.name}")\n'
)
_FENCED_LLM_RESPONSE = f"Here it is:\n```python\n{_GENERATED_NODE_SOURCE}```\n"

# A bare ``...`` body: the REAL validator rejects it.
_STUB_BODY_SOURCE = _SIGNATURE + "    ...\n"

# A real body that returns an int for the result model: the REAL mypy flags it.
_TYPE_ERROR_SOURCE = _SIGNATURE + "    return 123\n"

# A standard-library submodule that does not exist: the answer check lets a
# standard-library import through, the REAL mypy leg must not.
_MISSING_IMPORT_SOURCE = (
    "import collections.does_not_exist\n\n" + _GENERATED_NODE_SOURCE
)


# OMN-21153: the per-handler test the spec pins. It imports the generated
# handler from the top-level package the acceptance control lays out.
_HANDLER_TEST_SOURCE = """\
from node_greeter_compute.handlers.handler_greeter_compute import (
    HandlerNodeGreeterCompute,
)
from node_greeter_compute.models.model_greeter_compute import (
    ModelNodeGreeterComputeRequest,
)


def test_handle_greets_by_name():
    request = ModelNodeGreeterComputeRequest(name="omni")
    assert HandlerNodeGreeterCompute().handle(request).greeting == "hello omni"
"""

# Behaviorally broken but structurally clean (real body, type-checks): only the
# acceptance control's test catches it.
_STUB_MUTANT_HANDLER_SOURCE = (
    _SIGNATURE + '    return ModelNodeGreeterComputeResult(greeting="")\n'
)


class _StubInference:
    """Deterministic inference double — duck-typed ``infer``, no ABC, no network.

    Pins the single non-deterministic locus (§4). Everything downstream of this
    hop is asserted; the hop itself is never asserted for determinism.
    """

    def __init__(self, response: str) -> None:
        self._response = response

    async def infer(
        self,
        model_key: str,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float,
        temperature: float | None = None,
        response_format: object | None = None,
        protocol_selection: object | None = None,
    ) -> str:
        return self._response


class _Spy:
    """Wrap a real handler to count how many times its ``handle`` actually ran.

    This is the replay-proven evidence that each ``*Outcome`` originated from a
    REAL handler, not a synthesized double: the assertions read ``.calls``.
    """

    def __init__(self, inner: object) -> None:
        self._inner = inner
        self.calls = 0

    def handle(self, request: object) -> object:
        self.calls += 1
        return self._inner.handle(request)  # type: ignore[attr-defined]


def _decode(message: object) -> ModelEventEnvelope[object]:
    return ModelEventEnvelope.model_validate_json(message.value)  # type: ignore[attr-defined]


class _RealFactory:
    """Wires every real handler to the bus; the test bodies just publish + assert.

    Each subscriber plays the runtime's role ONLY — decode the wire envelope,
    validate it into the contract's declared model, call the REAL handler, and
    republish the result on the correct topic (correlation preserved). No
    business logic lives here: the validation / type-check / serialize / join
    logic is entirely in the real handlers.
    """

    def __init__(
        self,
        bus: EventBusInmemory,
        llm_response: str,
        serialize_verdict: ModelContractDocument | None = None,
    ) -> None:
        self._bus = bus
        # OMN-21151 test seam: the serialize leg's published verdict may be
        # pinned. The real serializer's own assembly path cannot emit a failing
        # lint (its document model always carries the required sections), so a
        # failing-lint run pins the exact wire verdict the serialize node
        # publishes when its lint gate trips, and proves the downstream factory
        # (reducer -> orchestrator -> file writer) stops. Everything else runs
        # real.
        self._serialize_verdict = serialize_verdict
        self.orchestrator = HandlerHybridCodegenOrchestrator()
        self.llm = HandlerLlmCodegen(_StubInference(llm_response))
        self.validator = _Spy(HandlerGeneratedCodeValidator())
        self.mypy = _Spy(HandlerMypyCheck())
        self.serialize = _Spy(HandlerContractSerialize())
        self.reducer = _Spy(HandlerCodegenOutcomeReducer())
        self.handler_test = _Spy(HandlerCodegenHandlerTest())
        self.file_writer = HandlerCodegenFileWriter()
        self.completed: list[ModelCodegenCompleted] = []
        self._unsubs: list[Callable[[], Awaitable[None]]] = []

    async def _publish(
        self, payload: BaseModel, topic: str, correlation_id: object
    ) -> None:
        if isinstance(payload, ModelCodegenSpec):
            payload = payload.model_copy(update={"correlation_id": str(correlation_id)})
        await self._bus.publish_envelope(
            ModelEventEnvelope(
                payload=payload, correlation_id=correlation_id, event_type=topic
            ),
            topic,
        )

    async def _sub(
        self,
        topic: str,
        on_message: Callable[[object], Awaitable[None]],
        group: str,
    ) -> None:
        self._unsubs.append(
            await self._bus.subscribe(topic, on_message=on_message, group_id=group)
        )

    async def wire(self) -> None:
        # 1. Reducer FIRST — its llm-generated SEED subscriber must run before the
        #    orchestrator's llm-generated subscriber, or the synchronous depth-first
        #    drive would reach a verdict before the reducer seeds its store.
        await self._sub(_T_LLM_GENERATED, self._reduce_seed, "reducer-seed")
        await self._sub(_T_VALIDATION_COMPLETED, self._reduce_validation, "reducer-val")
        await self._sub(_T_TYPECHECK_COMPLETED, self._reduce_typecheck, "reducer-mypy")
        await self._sub(_T_SERIALIZE_COMPLETED, self._reduce_serialize, "reducer-ser")
        # 2. Owned effects + the three pure downstream nodes.
        await self._sub(_T_LLM_GENERATE, self._on_llm, "llm-effect")
        await self._sub(_T_VALIDATE, self._on_validate, "validator")
        await self._sub(_T_TYPECHECK, self._on_typecheck, "mypy")
        await self._sub(_T_SERIALIZE, self._on_serialize, "serialize")
        await self._sub(_T_HANDLER_TEST, self._on_handler_test, "handler-test")
        await self._sub(_T_FILE_WRITE, self._on_file_write, "file-writer")
        # 3. Orchestrator (consumes llm-generated AFTER the reducer seed).
        for topic in _ORCHESTRATOR_SUBSCRIBE:
            await self._sub(topic, self._on_orchestrator, "orchestrator")
        # 4. Terminal collector.
        await self._sub(_T_COMPLETED, self._on_terminal, "terminal")

    async def drive(self, spec: ModelCodegenSpec) -> None:
        await self._publish(spec, _T_START, uuid4())

    async def close(self) -> None:
        for unsub in self._unsubs:
            await unsub()

    # -- subscribers (runtime role only) ---------------------------------
    async def _on_orchestrator(self, message: object) -> None:
        env = _decode(message)
        request = _TOPIC_TO_INPUT_MODEL[str(env.event_type)].model_validate(env.payload)
        emitted = self.orchestrator.handle(request)
        await self._publish(emitted, _resolve_emit_topic(emitted), env.correlation_id)

    async def _on_llm(self, message: object) -> None:
        env = _decode(message)
        command = ModelLlmGenerateCommand.model_validate(env.payload)
        result = await self.llm.handle(command)
        await self._publish(result, _T_LLM_GENERATED, env.correlation_id)

    async def _on_validate(self, message: object) -> None:
        env = _decode(message)
        request = ModelGeneratedCodeValidatorRequest.model_validate(env.payload)
        verdict = self.validator.handle(request)
        await self._publish(verdict, _T_VALIDATION_COMPLETED, env.correlation_id)

    async def _on_typecheck(self, message: object) -> None:
        env = _decode(message)
        request = ModelMypyCheckRequest.model_validate(env.payload)
        verdict = self.mypy.handle(request)
        await self._publish(verdict, _T_TYPECHECK_COMPLETED, env.correlation_id)

    async def _on_serialize(self, message: object) -> None:
        env = _decode(message)
        if self._serialize_verdict is not None:
            # Correlation echo, exactly as the real handler does for the join.
            verdict = self._serialize_verdict.model_copy(
                update={"correlation_id": str(env.correlation_id)}
            )
        else:
            request = ModelContractAssemblyRequest.model_validate(env.payload)
            verdict = self.serialize.handle(request)
        await self._publish(verdict, _T_SERIALIZE_COMPLETED, env.correlation_id)

    async def _on_handler_test(self, message: object) -> None:
        env = _decode(message)
        command = ModelCodegenHandlerTestCommand.model_validate(env.payload)
        result = await asyncio.to_thread(self.handler_test.handle, command)
        await self._publish(result, _T_HANDLER_TEST_COMPLETED, env.correlation_id)

    async def _on_file_write(self, message: object) -> None:
        env = _decode(message)
        command = ModelFileWriteCommand.model_validate(env.payload)
        result = self.file_writer.handle(command)
        await self._publish(result, _T_FILES_WRITTEN, env.correlation_id)

    async def _reduce(self, message: object, model_cls: type[BaseModel]) -> None:
        env = _decode(message)
        outcome = self.reducer.handle(model_cls.model_validate(env.payload))
        if outcome is not None:
            await self._publish(
                outcome, _OUTCOME_TOPIC[type(outcome)], env.correlation_id
            )

    async def _reduce_seed(self, message: object) -> None:
        await self._reduce(message, ModelLlmGenerateResult)

    async def _reduce_validation(self, message: object) -> None:
        await self._reduce(message, ModelGeneratedCodeValidation)

    async def _reduce_typecheck(self, message: object) -> None:
        await self._reduce(message, ModelMypyCheckResult)

    async def _reduce_serialize(self, message: object) -> None:
        await self._reduce(message, ModelContractDocument)

    async def _on_terminal(self, message: object) -> None:
        self.completed.append(
            ModelCodegenCompleted.model_validate(_decode(message).payload)
        )


def _statements(source: str) -> str:
    """The module's statements without its docstring, so the header and line breaks do not count."""
    body = ast.parse(source).body
    if isinstance(body[0], ast.Expr):
        body = body[1:]
    return ast.dump(ast.Module(body=body, type_ignores=[]))


def _joined(answer: str) -> str:
    """The handler module the program makes of an answer."""
    frame = render_decision_frame(_spec("NodeGreeterCompute", Path("unused")))
    return join_answer(frame, answer)[0]


def _spec(node_name: str, target_root: Path) -> ModelCodegenSpec:
    return ModelCodegenSpec(
        inputs={"name": {"type": "str"}},
        outputs={"greeting": {"type": "str"}},
        rule="Greet by name.",
        node_name=node_name,
        namespace="omninode.services.greeter.compute",
        archetype="compute",
        command_topic="onex.cmd.omnimarket.sample-requested.v1",
        terminal_topic="onex.evt.omnimarket.sample-completed.v1",
        owner="OmniNode Platform Team",
        caller_ticket="OMN-28400",
        caller_criterion="AC5",
        base_class="NodeCompute",
        handler_method="handle",
        description="Greets a subject by name",
        target_root=str(target_root),
        handler_test_source=_HANDLER_TEST_SOURCE,
    )


@pytest.mark.asyncio
async def test_real_factory_produces_compliant_node(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """Full six-leg replay through REAL handlers ends COMPLETED with a node on disk."""
    await event_bus.start()
    target_root = tmp_path / "node_greeter_compute"
    factory = _RealFactory(event_bus, _FENCED_LLM_RESPONSE)
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.COMPLETED
    assert factory.completed[0].node_name == "NodeGreeterCompute"

    # Every pure downstream leg + the reducer + the acceptance control ran
    # for real (not a double).
    assert factory.validator.calls == 1, "real validator never ran"
    assert factory.mypy.calls == 1, "real mypy never ran"
    assert factory.serialize.calls == 1, "real serializer never ran"
    assert factory.handler_test.calls == 1, "real handler-test control never ran"
    # reducer: 1 seed + 3 verdict joins = 4 invocations.
    assert factory.reducer.calls == 4, factory.reducer.calls

    # A compliant node landed on disk as a CANONICAL node package (OMN-21152):
    # <target>/omnimarket/nodes/node_<x>/{__init__.py, contract.yaml,
    # metadata.yaml, handlers/{__init__.py, handler_<x>.py},
    # .rsd_provenance.json}.
    pkg_dir = target_root / "omnimarket" / "nodes" / "node_greeter_compute"
    written = (pkg_dir / "handlers" / "handler_greeter_compute.py").read_text()
    assert _statements(written) == _statements(_joined(_GENERATED_NODE_SOURCE))
    # The contract.yaml carries the REAL serializer's lint-passed body plus the
    # canonical envelope, and its handler_routing names the generated class
    # (OMN-21152).
    contract_text = (pkg_dir / "contract.yaml").read_text()
    assert contract_text.strip(), "real serializer produced empty contract.yaml"
    contract = yaml.safe_load(contract_text)
    assert contract["name"] == "node_greeter_compute"
    routing = contract["handler_routing"]
    assert routing["handlers"][0]["handler"]["name"] == "HandlerNodeGreeterCompute"
    assert (
        routing["handlers"][0]["handler"]["module"]
        == "omnimarket.nodes.node_greeter_compute.handlers.handler_greeter_compute"
    )
    assert (pkg_dir / "metadata.yaml").exists()
    assert (pkg_dir / "__init__.py").exists()
    assert (pkg_dir / "handlers" / "__init__.py").exists()
    # OMN-21153: the per-handler test ships in the package.
    assert (pkg_dir / "tests" / "__init__.py").exists()
    assert (
        (pkg_dir / "tests" / "test_handler_greeter_compute.py")
        .read_text()
        .endswith(
            _HANDLER_TEST_SOURCE.replace("from node_", "from omnimarket.nodes.node_")
        )
    )
    assert (pkg_dir / ".rsd_provenance.json").exists()

    await factory.close()
    await event_bus.close()


@pytest.mark.asyncio
async def test_stub_source_rejected_by_real_validator(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """Source the OLD fake would PASS is rejected by the REAL validator (stub body).

    RED-then-GREEN: ``_double_validate`` only checked ``ast.parse`` + class
    presence, so it would have COMPLETED this run. The real validator detects the
    ``...`` stub body -> is_valid=False -> REJECTED_VALIDATION with a stub issue.
    """
    await event_bus.start()
    target_root = tmp_path / "unused"
    factory = _RealFactory(event_bus, _STUB_BODY_SOURCE)
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.REJECTED_VALIDATION
    assert any(
        "stub method: decide" in issue for issue in factory.completed[0].issues
    ), factory.completed[0].issues
    assert factory.validator.calls == 1
    # The type-check leg is never reached; the fake would have run it green.
    assert factory.mypy.calls == 0
    assert not target_root.exists()

    await factory.close()
    await event_bus.close()


@pytest.mark.asyncio
async def test_missing_import_rejected_by_real_mypy(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """Source importing a nonexistent module ends REJECTED_TYPECHECK, no files.

    OMN-21150 RED-then-GREEN: before the fix the mypy leg inherited the consumer
    request model's ``ignore_missing_imports=True`` default, so mypy swallowed
    the phantom ``omnimarket.does_not_exist`` import and this run COMPLETED with
    files on disk whose import fails the moment they are loaded.
    """
    await event_bus.start()
    target_root = tmp_path / "unused"
    factory = _RealFactory(event_bus, _MISSING_IMPORT_SOURCE)
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.REJECTED_TYPECHECK, (
        factory.completed[0]
    )
    # Validation passed (leg ran, no stub) and the REAL mypy leg rejected the
    # unresolved import; serialize/file-write are never reached.
    assert factory.validator.calls == 1
    assert factory.mypy.calls == 1
    assert factory.serialize.calls == 0
    assert not target_root.exists()

    await factory.close()
    await event_bus.close()


@pytest.mark.asyncio
async def test_type_error_rejected_by_real_mypy(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """Source that passes validation but fails REAL mypy ends REJECTED_TYPECHECK.

    RED-then-GREEN: the OLD type-check leg hardcoded ``success=True``, so it could
    never surface a type error — it would have COMPLETED. The real mypy handler
    flags the ``-> str`` method returning an int.
    """
    await event_bus.start()
    target_root = tmp_path / "unused"
    factory = _RealFactory(event_bus, _TYPE_ERROR_SOURCE)
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.REJECTED_TYPECHECK, (
        factory.completed[0]
    )
    # Validation passed (leg ran, no stub) and mypy ran and rejected.
    assert factory.validator.calls == 1
    assert factory.mypy.calls == 1
    # Serialize is never reached on a type-check rejection.
    assert factory.serialize.calls == 0
    assert not target_root.exists()

    await factory.close()
    await event_bus.close()


@pytest.mark.asyncio
async def test_stub_mutant_handler_rejected_by_handler_test(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """OMN-21153: a behaviorally-broken handler is rejected, nothing written.

    RED-then-GREEN: the pinned handler source passes the real validator
    (non-empty body, no markers) and the real mypy leg (type-clean), and before
    OMN-21153 the factory wrote its files and COMPLETED. The acceptance control
    runs the spec's pinned test against it, the test fails at the call, and the
    run ends rejected_handler_test with no file on disk.
    """
    await event_bus.start()
    target_root = tmp_path / "unused"
    factory = _RealFactory(event_bus, _STUB_MUTANT_HANDLER_SOURCE)
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.REJECTED_HANDLER_TEST, (
        factory.completed[0]
    )
    assert factory.completed[0].issues, "a rejection must say why"
    # The full prefix ran real; the file-write leg is never reached.
    assert factory.validator.calls == 1
    assert factory.mypy.calls == 1
    assert factory.handler_test.calls == 1
    assert not target_root.exists()

    await factory.close()
    await event_bus.close()


@pytest.mark.asyncio
async def test_real_handler_accepted_and_written(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """OMN-21153 companion: the real handler passes the control and is written.

    The same pinned test, the real handler: the control accepts (test passed
    the handler, failed the stub mutant) and the factory writes the package
    including the test that accepted it.
    """
    await event_bus.start()
    target_root = tmp_path / "node_greeter_compute"
    factory = _RealFactory(event_bus, _FENCED_LLM_RESPONSE)
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.COMPLETED, (
        factory.completed[0]
    )
    assert factory.handler_test.calls == 1
    assert _statements(
        (
            target_root
            / "omnimarket"
            / "nodes"
            / "node_greeter_compute"
            / "handlers"
            / "handler_greeter_compute.py"
        ).read_text()
    ) == _statements(_joined(_GENERATED_NODE_SOURCE))

    await factory.close()
    await event_bus.close()


_LINT_FAIL_VERDICT = ModelContractDocument(
    contract_yaml="metadata: 5\n",
    contract_sha256="deadbeef",
    subcontracts_rendered=(),
    lint_status=EnumLintStatus.FAIL,
    lint_messages=("metadata section is not a mapping",),
)


@pytest.mark.asyncio
async def test_contract_lint_failure_writes_no_file(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """A run whose generated contract fails its lint writes no file (OMN-21151).

    RED-then-GREEN: before the fix ModelCodegenSerializeOutcome carried only
    state, so _on_serialize_outcome wrote files whatever the lint said and this
    run COMPLETED with an unlintable contract.yaml on disk. The serialize leg's
    published verdict is pinned to the exact wire shape the serialize node
    emits when its lint gate trips (a real ModelContractDocument with
    lint_status FAIL); the reducer, orchestrator and file writer all run real.
    """
    await event_bus.start()
    target_root = tmp_path / "node_greeter_compute"
    factory = _RealFactory(
        event_bus, _FENCED_LLM_RESPONSE, serialize_verdict=_LINT_FAIL_VERDICT
    )
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.REJECTED_CONTRACT_LINT, (
        factory.completed[0]
    )
    assert factory.completed[0].issues == ("metadata section is not a mapping",)
    # The full prefix ran real: llm -> validator -> mypy -> serialize verdict
    # joined by the reducer; only the file-write leg is never reached.
    assert factory.validator.calls == 1
    assert factory.mypy.calls == 1
    assert factory.reducer.calls == 4, factory.reducer.calls
    assert not target_root.exists()

    await factory.close()
    await event_bus.close()


@pytest.mark.asyncio
async def test_contract_lint_pass_still_writes_files(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    """The companion passing case: a lint-passing contract still writes its files.

    Same harness, same pinned-verdict path, lint PASS: the orchestrator emits
    the file-write command and the real file writer lands every generated file.
    """
    await event_bus.start()
    target_root = tmp_path / "node_greeter_compute"
    verdict = _LINT_FAIL_VERDICT.model_copy(
        update={
            "contract_yaml": "name: node_greeter_compute\n",
            "lint_status": EnumLintStatus.PASS,
            "lint_messages": (),
        }
    )
    factory = _RealFactory(event_bus, _FENCED_LLM_RESPONSE, serialize_verdict=verdict)
    await factory.wire()
    await factory.drive(_spec("NodeGreeterCompute", target_root))

    assert len(factory.completed) == 1
    assert factory.completed[0].status is EnumCodegenStatus.COMPLETED, (
        factory.completed[0]
    )
    # OMN-21152: the files land as the canonical node package.
    pkg = target_root / "omnimarket" / "nodes" / "node_greeter_compute"
    assert (pkg / "handlers" / "handler_greeter_compute.py").exists()
    assert (pkg / "contract.yaml").exists()
    assert (pkg / "metadata.yaml").exists()
    assert (pkg / ".rsd_provenance.json").exists()

    await factory.close()
    await event_bus.close()
