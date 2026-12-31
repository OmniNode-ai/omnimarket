# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus-bound harness delegation handler of the delegation call effect (OMN-26219).

``handle(request) -> result`` over ``ModelHarnessBackendCallRequest``. The ports are
built on first use from the lane overlay's bound dependencies, so auto-wiring can
construct this handler unbound and an unbound overlay refuses at the first call, not
at start-up (the same shape as ``HandlerDelegationTarget``). Which harness backends
exist, their models and their order come from the delegation routing overlay; the
Claude Code environment and credential references come from the ``delegation_adapters``
document, under the call site this contract's ``harness_backend_call`` block names.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from importlib import resources
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

import yaml

from omnimarket.events.provider_quota import EnumProviderQuotaSource
from omnimarket.handlers.container.container_claude_api_call import (
    bind_claude_api_call,
)
from omnimarket.handlers.container.container_overlay_dependencies import (
    declared_handler_dependencies,
    overlay_documents,
    packaged_factory,
    process_environment,
    require_dependencies,
)
from omnimarket.inference import provider_quota_state
from omnimarket.inference.provider_quota_observation import (
    EmitEffectQuotaObservationSink,
    ProtocolProviderQuotaObservationSink,
)
from omnimarket.nodes.node_llm_delegation_call_effect.codex_harness_policy import (
    PACKAGE,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_codex_harness_attempt import (
    HandlerCodexHarnessAttempt,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_delegation_target import (
    load_delegation_config,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_answer_gate import (
    HandlerHarnessAnswerGate,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_lab_agent_local_rung import (
    HandlerLabAgentLocalRung,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
)
from omnimarket.projection.protocol_database import DatabaseAdapter
from omnimarket.protocols.protocol_claude_api_backend_call import (
    ProtocolClaudeApiBackendCall,
)

logger = logging.getLogger(__name__)

ClaudeApiBinding = Callable[..., ProtocolClaudeApiBackendCall]

_CONTRACT_BLOCK = "harness_backend_call"


def _contract_block() -> dict[str, Any]:
    contract = yaml.safe_load(
        resources.files(PACKAGE).joinpath("contract.yaml").read_text()
    )
    block = contract[_CONTRACT_BLOCK]
    assert isinstance(block, dict)
    return block


def harness_attempt_event_id(request_id: UUID, attempt: int) -> str:
    """The emit-safe id of attempt ``attempt`` of ``request_id``; stable across replays.

    The emit request refuses ``:`` in an id, so the attempt counter is folded into a
    UUID rather than appended to the request id.
    """
    return str(uuid5(NAMESPACE_URL, f"harness-attempt:{request_id}:{attempt}"))


class HandlerHarnessCostPublisher:
    """Publishes the one cost record each attempt leaves, on the topic the contract declares."""

    def __init__(self, topic: str) -> None:
        self._topic = topic

    def record(self, attempt: ModelHarnessAttemptRecord) -> None:
        from omnimarket.events.emit_effect_topic_publisher import (
            EmitEffectTopicPublisher,
        )

        key = str(attempt.request_id)
        EmitEffectTopicPublisher().publish(
            topic=self._topic,
            event_type="delegation.harness.attempt.recorded",
            payload=attempt.model_dump(mode="json"),
            event_id=harness_attempt_event_id(attempt.request_id, attempt.attempt),
            correlation_id=key,
            partition_key=key,
        )


class HandlerHarnessDelegation:
    """Canonical typed handler: one delegation through the declared harness backends."""

    def __init__(
        self,
        event_bus: Any = None,
        dependencies: Mapping[str, object] | None = None,
        call: HandlerHarnessBackendCall | None = None,
        in_process: bool = False,
        claude_api: ClaudeApiBinding = bind_claude_api_call,
        quota_snapshot: Callable[[], provider_quota_state.ModelProviderQuotaSnapshot]
        | None = None,
        quota_sink: Callable[
            [], ProtocolProviderQuotaObservationSink
        ] = EmitEffectQuotaObservationSink,
    ) -> None:
        self._bus = event_bus
        self._dependencies = dependencies
        self._call = call
        # OMN-27099: a pin to a declared Claude API backend is one call to the provider, not a process.
        self._bind_claude_api = claude_api
        self._claude_api: ProtocolClaudeApiBackendCall | None = None
        # OMN-28300: True when the caller's own process runs the harness, not the deployed runtime.
        self._in_process = in_process
        self._quota_snapshot = (
            quota_snapshot
            if quota_snapshot is not None
            else self._runtime_quota_snapshot
        )
        self._quota_sink = quota_sink

    @staticmethod
    def _runtime_quota_snapshot() -> provider_quota_state.ModelProviderQuotaSnapshot:
        """Resolve the deployed lane's reader only when a metered rung needs it."""
        return provider_quota_state.read_provider_quota_snapshot(
            provider_quota_state.resolve_provider_quota_reader(), tenant_id=None
        )

    @classmethod
    def for_local_dispatch(
        cls,
        snapshot: Callable[[], provider_quota_state.ModelProviderQuotaSnapshot],
        sink: ProtocolProviderQuotaObservationSink,
        evidence_store: DatabaseAdapter,
    ) -> HandlerHarnessDelegation:
        """Share the local dispatcher's existing reader, sink and evidence store."""
        record = packaged_factory(PACKAGE, _CONTRACT_BLOCK, "local_record_factory")
        recorded = record(inner=sink, store=lambda: evidence_store)
        return cls(
            in_process=True, quota_snapshot=snapshot, quota_sink=lambda: recorded
        )

    @classmethod
    def for_local_store(
        cls, evidence_store: Callable[[], DatabaseAdapter]
    ) -> HandlerHarnessDelegation:
        """A broker client running a pin itself records and reads its local evidence profile."""

        def snapshot() -> provider_quota_state.ModelProviderQuotaSnapshot:
            record: Any = packaged_factory(
                PACKAGE, _CONTRACT_BLOCK, "local_record_factory"
            )
            reader = record.reader_for(evidence_store())
            return provider_quota_state.read_provider_quota_snapshot(
                reader, tenant_id=None
            )

        def sink() -> ProtocolProviderQuotaObservationSink:
            record = packaged_factory(PACKAGE, _CONTRACT_BLOCK, "local_record_factory")
            recording: ProtocolProviderQuotaObservationSink = record(
                inner=EmitEffectQuotaObservationSink(), store=evidence_store
            )
            return recording

        return cls(in_process=True, quota_snapshot=snapshot, quota_sink=sink)

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    def _bind(self) -> HandlerHarnessBackendCall:
        if self._call is None:
            bound = (
                self._dependencies
                if self._dependencies is not None
                else require_dependencies(declared_handler_dependencies(PACKAGE))
            )
            documents = overlay_documents(bound)
            block = _contract_block()
            config = load_delegation_config(documents)
            site = config["call_sites"][block["agents_call_site"]]
            agents = site.get("agents", {})
            self._call = HandlerHarnessBackendCall(
                runner=HandlerHarnessProcessRunner(
                    environment=process_environment(bound),
                    agents=agents,
                    settings=documents,
                    codex=HandlerCodexHarnessAttempt(dependencies=bound),
                    local_rung=HandlerLabAgentLocalRung(),
                    in_process=self._in_process,
                ),
                gate=HandlerHarnessAnswerGate(),
                cost_sink=HandlerHarnessCostPublisher(block["attempt_topic"]),
                quota=packaged_factory(PACKAGE, _CONTRACT_BLOCK, "quota_factory")(
                    agents=agents,
                    snapshot=self._quota_snapshot,
                    sink=self._quota_sink(),
                    source=(
                        EnumProviderQuotaSource.INPROCESS_EFFECT
                        if self._in_process
                        else EnumProviderQuotaSource.RUNTIME_ORCHESTRATOR
                    ),
                ),
            )
        return self._call

    async def handle(
        self, request: ModelHarnessBackendCallRequest
    ) -> ModelHarnessBackendCallResult:
        if request.pinned_backend_id is not None:
            if self._claude_api is None:
                self._claude_api = self._bind_claude_api(
                    gate=HandlerHarnessAnswerGate(),
                    cost_sink=HandlerHarnessCostPublisher(
                        _contract_block()["attempt_topic"]
                    ),
                )
            if self._claude_api.backend(request.pinned_backend_id) is not None:
                return await self._claude_api.handle(request)
        return await self._bind().handle(request)


__all__ = ["HandlerHarnessCostPublisher", "HandlerHarnessDelegation"]
