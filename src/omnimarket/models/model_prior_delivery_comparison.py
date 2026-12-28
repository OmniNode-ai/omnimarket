# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the shared comparison of quoted criteria with a ticket contract (OMN-28678)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_prior_delivery_state import EnumPriorDeliveryState


class ModelAskedLabel(BaseModel):
    """One label and the criterion line quoted for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    statement: str


class ModelPriorDeliveryComparisonRequest(BaseModel):
    """The ticket, its contract text (None when it could not be read) and the labels asked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str = Field(min_length=1)
    contract_text: str | None
    asked: tuple[ModelAskedLabel, ...]


class ModelLabelComparison(BaseModel):
    """One label: BOUND with its live binding ids, else the reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    state: EnumPriorDeliveryState
    reason: str = ""
    binding_ids: tuple[str, ...] = ()
    statement: str = ""


class ModelPriorDeliveryComparisonResult(BaseModel):
    """One answer per distinct asked label, in the order asked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    labels: tuple[ModelLabelComparison, ...]
