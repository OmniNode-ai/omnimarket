# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationOrchestrator: fold each message through the reducer and send what it returns (OMN-28423).

Exemplar: ``node_code_eval_trial_orchestrator``. It holds no rule: it finds the run a message belongs to, calls
the pure reducer and returns its emissions. It waits for nothing and reads no clock. The run state is held in
memory by correlation id, in one store of the process: the runtime constructs one instance per handler entry of
the contract, so a store per instance would never see an answer to the run another instance started. A delegation reply names only its own call's id, so the run is found from the calls
the stored states wait for. A durable row needs a table and a lookup by call id, which this node does not have.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID, uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from pydantic import BaseModel

from omnimarket.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.models.function_generation import (
    ModelGenerationReduceInput,
    ModelGenerationRunRequest,
    ModelGenerationState,
    ModelTestRunCompleted,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_orchestrator.overlay import (
    load_limits,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import (
    HandlerFunctionGenerationReducer,
)

# The runs of this process. A restart loses them.
RUNS: dict[UUID, ModelGenerationState] = {}


class HandlerFunctionGenerationOrchestrator:
    """One reducer transition per consumed message."""

    def __init__(
        self,
        *,
        reducer: HandlerFunctionGenerationReducer | None = None,
        limits: Callable[[], ModelFunctionGenerationOverlay | None] = load_limits,
    ) -> None:
        self._reducer = reducer
        self._limits = limits
        self._states = RUNS

    @property
    def handler_type(self) -> str:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> str:
        return "ORCHESTRATOR"

    def _run_of(self, request: BaseModel) -> UUID | None:
        if isinstance(request, ModelGenerationRunRequest):
            return request.correlation_id
        if isinstance(request, ModelTestRunCompleted):
            return request.run_id
        if isinstance(request, ModelDelegationResult):
            call = str(request.correlation_id)
            return next(
                (run for run, state in self._states.items() if call in state.pending),
                None,
            )
        return None

    def _reducer_port(self) -> HandlerFunctionGenerationReducer:
        if self._reducer is None:
            from omnimarket.nodes.node_function_generation_orchestrator.container.container_inmemory import (
                bind_reducer,
            )

            self._reducer = bind_reducer()
        return self._reducer

    def handle(self, request: BaseModel) -> list[BaseModel]:
        """Apply one message to its run; return what to publish."""
        run_id = self._run_of(request)
        if run_id is None:
            return []
        starting = isinstance(request, ModelGenerationRunRequest)
        out = self._reducer_port().handle(
            ModelGenerationReduceInput.model_validate(
                {
                    "state": self._states.get(run_id),
                    "message": request,
                    "limits": self._limits() if starting else None,
                }
            )
        )
        if out.state is not None:
            self._states[run_id] = out.state
        return list(out.emissions)

    async def handle_async(self, request: BaseModel) -> ModelHandlerOutput[None]:
        """Runtime entrypoint: the emissions as publishable handler output."""
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=uuid4(),
            correlation_id=self._run_of(request) or uuid4(),
            handler_id="node_function_generation_orchestrator.run",
            events=tuple(self.handle(request)),
        )


__all__ = ["HandlerFunctionGenerationOrchestrator"]
