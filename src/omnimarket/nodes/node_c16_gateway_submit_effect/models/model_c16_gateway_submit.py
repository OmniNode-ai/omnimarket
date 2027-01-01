# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of one C16 gateway submission: the request, one gateway answer and the result.

The request names the API key by its secret reference; no model holds the key itself.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelC16GatewaySubmitRequest(BaseModel):
    """What to submit, where, and how the refusal that admitted no run is handled.

    ``refusal_pause_s`` is the pause before a submit the gateway could not authenticate is
    sent once more; None never sends it again.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(min_length=1)
    workflow_type: str = Field(min_length=1)
    payload: dict[str, object]
    api_key_ref: str = Field(min_length=1)
    timeout_s: float = Field(gt=0)
    refusal_pause_s: float | None = Field(default=None, ge=0)


class ModelC16GatewaySubmission(BaseModel):
    """One submission as the gateway answered it; ``submit_status`` is None when no answer arrived."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    submit_status: int | None
    workflow_id: str | None
    correlation_id: str
    error: str | None
    resent: bool = False


class ModelC16GatewaySubmitResult(ModelC16GatewaySubmission):
    """The submission to grade, and ``refused``: the earlier one the gateway could not authenticate."""

    refused: tuple[ModelC16GatewaySubmission, ...] = ()
