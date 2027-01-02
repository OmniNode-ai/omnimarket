# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The typed request of the Claude-first routing entry (OMN-27099)."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field


class ModelClaudeBackendFirstRequest(BaseModel):
    """One delegation dispatch argument mapping, offered to the Claude-first entry.

    ``dispatch`` is exactly the argument mapping the module's
    ``claude_backend_first`` decision reads. The ``claude_backend_first``
    operation of node_delegation_routing_reducer names this record as its
    event_model, so the runtime validates a payload to this record before
    HandlerClaudeBackendFirst.handle runs, and the dispatcher's payload type
    scoping (OMN-12416) never offers this record to the ModelRoutingIntent
    entry, nor a ModelRoutingIntent to this one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dispatch: Mapping[str, object] = Field(
        description="The delegation dispatch arguments the decision is made for.",
    )


__all__: list[str] = ["ModelClaudeBackendFirstRequest"]
