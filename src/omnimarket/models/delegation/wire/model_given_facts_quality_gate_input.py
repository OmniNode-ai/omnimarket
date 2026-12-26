# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The quality gate input of a run that was given facts beside its task (OMN-21367)."""

from __future__ import annotations

from omnibase_core.models.delegation.wire import ModelQualityGateInput
from pydantic import Field


class ModelGivenFactsQualityGateInput(ModelQualityGateInput):
    """The gate input, with the facts that alone can support a state claim."""

    state_claim_source: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="The facts given beside the task. None: grounding_source.",
    )


__all__: list[str] = ["ModelGivenFactsQualityGateInput"]
