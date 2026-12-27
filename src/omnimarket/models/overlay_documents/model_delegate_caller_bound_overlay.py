# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``delegate_caller_bound`` overlay through (OMN-18873).

How many delegation runs one job (caller lane) may have in flight on one host. The number lives only in the
store: it has no default here or in any contract.

A record may also name how long a call in an agent's shell waits for its run before it hands the run over
(OMN-20288). That shell's own limit cannot be read by a command in it.
"""

from __future__ import annotations

from annotated_types import Ge
from pydantic import BaseModel, ConfigDict, Field


class ModelDelegateCallerBoundOverlay(BaseModel):
    """The ``delegate_caller_bound`` overlay: whole numbers of at least 1."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runs_in_flight: int = Field(ge=1, strict=True)
    wait_seconds: int | None = Field(default=None, ge=1, strict=True)

    @classmethod
    def least_runs_in_flight(cls) -> int:
        """The smallest number the setting accepts, read from the field's own bound."""
        return next(
            int(str(rule.ge))
            for rule in cls.model_fields["runs_in_flight"].metadata
            if isinstance(rule, Ge)
        )


__all__ = ["ModelDelegateCallerBoundOverlay"]
