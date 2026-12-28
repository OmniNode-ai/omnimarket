# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One model call a cloud delegation paid for, as the usage-by-model rows book it (OMN-27474 r6 G5)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_usage_source import EnumUsageSource


class ModelCloudUsageCall(BaseModel):
    """What one attempt that reached a provider consumed, on the model that served it.

    The local path keeps the same facts per attempt (``_AttemptUsage`` in
    ``port_local_delegation_dispatch``); the cloud orchestrator keeps them on its
    workflow state so the terminal can book one usage call per model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_id: str = Field(min_length=1)
    # The customer-key route the call was reached through, else the model itself
    # (a direct call); None when the route is not known, which the usage row
    # serves as unknown, never as direct (OMN-25861, JG-19).
    backend: str | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    usage_source: EnumUsageSource = EnumUsageSource.UNKNOWN

    @property
    def carries_usage(self) -> bool:
        """A provider served tokens, or the call still recorded a cost."""
        return (
            self.cost_usd != 0 or self.prompt_tokens != 0 or self.completion_tokens != 0
        )


__all__ = ["ModelCloudUsageCall"]
