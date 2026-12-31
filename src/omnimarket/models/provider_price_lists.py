# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What is asked and answered when the kept model prices are renewed (OMN-26688 AC20)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelProviderPriceListsRequest(BaseModel):
    """Read every price list now. Which ones they are is data: ``provider_listing.public``
    and ``models_dev`` in configs/model_catalog.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelRenewedPriceList(BaseModel):
    """What became of one provider's list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Why it was not renewed: the outcome of the read, or None when it was.
    error: str | None
    #: When the list that is kept now was read; None when none is kept.
    read_at: str | None


class ModelPriceListLine(BaseModel):
    """One line that tells a person what became of a list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    failed: bool


class ModelProviderPriceListsResult(BaseModel):
    """What became of the models.dev price list and of each provider's own list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: How many models the kept copy of models.dev prices, and when it was read.
    models: int
    read_at: str | None
    error: str | None
    provider_lists: dict[str, ModelRenewedPriceList]
    lines: tuple[ModelPriceListLine, ...] = Field(exclude=True)
    #: True when any of the lists could not be renewed.
    failed: bool = Field(exclude=True)
