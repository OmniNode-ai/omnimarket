# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The quality gate intent that can carry facts given beside a task (OMN-21367)."""

from __future__ import annotations

from omnibase_core.models.delegation.wire import (
    ModelQualityGateIntent as ModelCoreQualityGateIntent,
)

from omnimarket.models.delegation.wire.model_given_facts_quality_gate_input import (
    ModelGivenFactsQualityGateInput,
)


class ModelQualityGateIntent(ModelCoreQualityGateIntent):
    """The same intent by name, which is what routes it, with the wider payload."""

    payload: ModelGivenFactsQualityGateInput


__all__: list[str] = ["ModelQualityGateIntent"]
