# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationOrchestrator: admit a run and send what the reducer's event names (OMN-28423).

It holds no state and no rule. A run command is passed on with the stored limits read for it;
the reducer's state event is turned into the commands and events it names. The run lives in the
row of node_function_generation_reducer, so a restart of this node loses nothing.

It is where calls leave the loop and replies enter it, so it is the one source of both times
(OMN-28637): each command goes out behind a receipt of its sending time, and each reply goes to
the reducer with its arrival time. The reducer reads no clock.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from uuid import uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
)
from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    ModelGenerationAnswered,
    ModelGenerationEarlierRunFound,
    ModelGenerationRunRequest,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationUnanswered,
    ModelGenerationVerdict,
    ModelTestRunCompleted,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_orchestrator.models import (
    DelegationRequest,
    GenerationCallSent,
    GenerationReplyArrived,
    GenerationRunAdmitted,
    GenerationTaskRequested,
    GenerationVerdict,
    TestRunRequest,
)

# --- moved from overlay.py ---

NODE_NAME = "node_function_generation_orchestrator"


def load_limits(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelFunctionGenerationOverlay | None:
    try:
        return load_store_setting(
            NODE_NAME, ModelFunctionGenerationOverlay, environ, store=store
        )
    except NodeOverlayError:
        return None


# --- the handler ---

_Reply = (
    ModelGenerationAnswered
    | ModelGenerationUnanswered
    | ModelTestRunCompleted
    | ModelGenerationEarlierRunFound
)
_Request = ModelGenerationRunRequest | ModelGenerationStateReduced | _Reply


#: The class this node declares for each shared one the state event names.
_DECLARED: dict[type[BaseModel], type[BaseModel]] = {
    ModelDelegationRequest: DelegationRequest,
    ModelTestRunRequest: TestRunRequest,
    ModelGenerationTaskRequested: GenerationTaskRequested,
    ModelGenerationVerdict: GenerationVerdict,
}


def _declared(emission: BaseModel) -> BaseModel:
    """The same values as this node's own class; an emission without one is passed as it is."""
    declared = _DECLARED.get(type(emission))
    if declared is None:
        return emission
    return declared.model_construct(
        _fields_set=set(emission.model_fields_set), **dict(emission)
    )


def _now() -> datetime:
    return datetime.now(UTC)


class HandlerFunctionGenerationOrchestrator:
    """One message in, what to publish out."""

    def __init__(
        self,
        *,
        limits: Callable[[], ModelFunctionGenerationOverlay | None] = load_limits,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._limits = limits
        self._clock = clock

    @property
    def handler_type(self) -> str:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> str:
        return "ORCHESTRATOR"

    def handle(self, request: _Request) -> list[BaseModel]:
        if isinstance(request, ModelGenerationRunRequest):
            return [
                GenerationRunAdmitted(
                    request=request, limits=self._limits(), admitted_at=self._clock()
                )
            ]
        if isinstance(request, ModelGenerationAnswered):
            return [GenerationReplyArrived(arrived_at=self._clock(), answered=request)]
        if isinstance(request, ModelGenerationUnanswered):
            return [
                GenerationReplyArrived(arrived_at=self._clock(), unanswered=request)
            ]
        if isinstance(request, ModelGenerationEarlierRunFound):
            return [GenerationReplyArrived(arrived_at=self._clock(), earlier=request)]
        if isinstance(request, ModelTestRunCompleted):
            return [GenerationReplyArrived(arrived_at=self._clock(), tested=request)]
        # The receipts go first, so a reply cannot reach the reducer ahead of its own.
        sent_at = self._clock()
        receipts = [
            GenerationCallSent(
                run_id=request.run_id, call_id=e.correlation_id, sent_at=sent_at
            )
            for e in request.emissions
            if isinstance(e, ModelDelegationRequest | ModelTestRunRequest)
        ]
        return [*receipts, *map(_declared, request.emissions)]

    async def handle_async(self, request: _Request) -> ModelHandlerOutput[None]:
        """Runtime entrypoint: the emissions as publishable handler output."""
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=uuid4(),
            correlation_id=request.run_id
            if isinstance(request, ModelGenerationStateReduced)
            else request.correlation_id,
            handler_id="node_function_generation_orchestrator.run",
            events=tuple(self.handle(request)),
        )


__all__ = ["NODE_NAME", "HandlerFunctionGenerationOrchestrator", "load_limits"]
