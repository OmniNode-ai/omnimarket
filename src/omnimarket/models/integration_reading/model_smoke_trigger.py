# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The trigger step of an event-driven node, for a reading lane (OMN-22478).

A reading lane can only observe; the one thing it may send is the node's declared ``smoke_request``. The request
names the node and the cell its contract declares; the result is the command to publish, or the reason there is none.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_smoke_request import ModelSmokeRequest


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelSmokeTriggerRequest(_Frozen):
    """The node, its declared smoke_request cell (None when it declares none) and the payload to send."""

    node: str = Field(min_length=1)
    smoke_request: ModelSmokeRequest | None
    payload: dict[str, Any]
    correlation_id: str = Field(min_length=1)


class ModelSmokeTriggerResult(_Frozen):
    """The command to publish, or the reason the node has no trigger step."""

    startable: bool
    refusal: str = ""
    topic: str = ""
    tenant_role: str = ""
    service_principal_ref: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str = ""


__all__ = ["ModelSmokeTriggerRequest", "ModelSmokeTriggerResult"]
