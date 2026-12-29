# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The commands and events the orchestrator publishes, declared by the node that publishes them (OMN-28637).

The runtime publishes a returned model on the topic ``published_events`` names for its class. Each class
adds nothing to the shared record that its consumers read. The end of a run is the node's terminal event
and keeps the shared class."""

from __future__ import annotations

from pydantic import Field

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.delegation.wire.model_token_limits import (
    DELEGATION_DEFAULT_MAX_TOKENS,
)
from omnimarket.models.function_generation import (
    ModelGenerationCallSent,
    ModelGenerationReplyArrived,
    ModelGenerationRunAdmitted,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
)


class GenerationCallSent(ModelGenerationCallSent):
    """When one command left the loop."""


class GenerationReplyArrived(ModelGenerationReplyArrived):
    """A reply as its sender wrote it, with its arrival time."""


class GenerationRunAdmitted(ModelGenerationRunAdmitted):
    """A run command with the stored limits read for it."""


class DelegationRequest(ModelDelegationRequest):
    """One function asked of a model.

    Function generation names no output limit, so the shared record's default is
    left off the wire and the route's limit applies (OMN-18925). A limit other
    than the default is sent.
    """

    max_tokens: int = Field(
        default=DELEGATION_DEFAULT_MAX_TOKENS,
        gt=0,
        exclude_if=lambda value: value == DELEGATION_DEFAULT_MAX_TOKENS,
    )


class TestRunRequest(ModelTestRunRequest):
    """One level's test file to run."""


class GenerationTaskRequested(ModelGenerationTaskRequested):
    """One event per task."""


class GenerationVerdict(ModelGenerationVerdict):
    """One event per test verdict or unanswered call."""


__all__ = [
    "DelegationRequest",
    "GenerationCallSent",
    "GenerationReplyArrived",
    "GenerationRunAdmitted",
    "GenerationTaskRequested",
    "GenerationVerdict",
    "TestRunRequest",
]
