# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationOrchestrator: admit a run and send what the reducer's event names (OMN-28423).

It holds no state and no rule. A run command is passed on with the stored limits read for it;
the reducer's state event is turned into the commands and events it names. The run lives in the
row of node_function_generation_reducer, so a restart of this node loses nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from pydantic import BaseModel

from omnimarket.models.function_generation import (
    ModelGenerationRunAdmitted,
    ModelGenerationRunRequest,
    ModelGenerationStateReduced,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_orchestrator.overlay import (
    load_limits,
)


class HandlerFunctionGenerationOrchestrator:
    """One message in, what to publish out."""

    def __init__(
        self,
        *,
        limits: Callable[[], ModelFunctionGenerationOverlay | None] = load_limits,
    ) -> None:
        self._limits = limits

    @property
    def handler_type(self) -> str:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> str:
        return "ORCHESTRATOR"

    def handle(
        self, request: ModelGenerationRunRequest | ModelGenerationStateReduced
    ) -> list[BaseModel]:
        if isinstance(request, ModelGenerationRunRequest):
            return [ModelGenerationRunAdmitted(request=request, limits=self._limits())]
        return list(request.emissions)

    async def handle_async(
        self, request: ModelGenerationRunRequest | ModelGenerationStateReduced
    ) -> ModelHandlerOutput[None]:
        """Runtime entrypoint: the emissions as publishable handler output."""
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=uuid4(),
            correlation_id=request.correlation_id
            if isinstance(request, ModelGenerationRunRequest)
            else request.run_id,
            handler_id="node_function_generation_orchestrator.run",
            events=tuple(self.handle(request)),
        )


__all__ = ["HandlerFunctionGenerationOrchestrator"]
