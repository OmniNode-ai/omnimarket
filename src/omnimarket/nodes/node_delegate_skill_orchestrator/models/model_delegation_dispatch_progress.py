# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request-local evidence of the dispatch stage cancelled by the handler."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallObservation,
)

DispatchStage = Literal[
    "dispatch",
    "subscribe",
    "publish",
    "terminal_wait",
    "terminal_cleanup",
    "effect_boot",
    "inference",
    "quality_gate",
]

logger = logging.getLogger(__name__)


class ModelDelegationDispatchProgress(BaseModel):
    """Shared by one handler and its wait_for child, never by unrelated runs.

    Besides the stage, a dispatch port records here what it has learned so far,
    so a run the handler's budget cancels can still say where it was routed,
    which key answered and every call it made. Nothing here is a secret value.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    stage: DispatchStage = "dispatch"
    cancelled_stage: DispatchStage | None = None
    failed_stage: DispatchStage | None = None
    # True from just before the port is called; a raise before it ran no rung.
    dispatch_started: bool = False
    # True once the port answered; a later raise is in building the terminal.
    dispatch_returned: bool = False
    # The cause and words of a run the port ended as failed. They outlive an
    # ending the response model refuses (OMN-18925).
    reported_cause: str = ""
    reported_error: str = ""
    # The port's own ladder of settled attempts, in the shape it returns on its
    # terminal. The port appends to this list in place.
    attempts: list[dict[str, object]] = Field(default_factory=list)
    # The rung whose attempt has started and not yet settled: its tier,
    # backend, model, host and provider, as the settled record would name them.
    in_flight_attempt: dict[str, object] | None = None
    in_flight_endpoint_ref: str | None = None
    in_flight_secret_ref: str | None = None
    # Provider calls the running effect reported for that rung, in order.
    in_flight_calls: list[ModelLlmDelegationCallObservation] = Field(
        default_factory=list
    )
    # The key provenance the last settled attempt observed.
    secret_source: EnumSecretSource | None = None
    secret_ref: str | None = None
    escalation_count: int = 0
    cost_usd: float = 0.0

    # The handler and its wait_for child share this request-local object. A
    # ContextVar assigned by the child alone would not reach the handler when
    # it builds a timeout/shutdown terminal. Never serialize the callback.
    _run_step_finalizer: Callable[[str, str], None] | None = PrivateAttr(default=None)

    def bind_run_step_finalizer(self, finalizer: Callable[[str, str], None]) -> None:
        self._run_step_finalizer = finalizer

    def finalize_run_steps(self, cause: str, reason: str) -> None:
        finalizer = self._run_step_finalizer
        self._run_step_finalizer = None
        if finalizer is not None:
            try:
                finalizer(cause, reason)
            except Exception:
                # Trace delivery must never replace the original failed
                # delegation with a second failure from its reporting path.
                logger.warning(
                    "interrupted run trace could not be finalized", exc_info=True
                )
