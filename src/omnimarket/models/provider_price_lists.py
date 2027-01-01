# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The kept model prices: how they are renewed, and how the cloud hands them on
(OMN-26688 AC20)."""

from __future__ import annotations

from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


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
    #: What a person can do when it was not renewed. Only the sentence tells it.
    next_step: str | None = Field(default=None, exclude=True)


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


class ModelTablePrice(BaseModel):
    """One row of the table ``provider_price_lists``. A price that the list does not
    state is None, never 0."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    model_id: str
    input_usd_per_million: Decimal | None
    output_usd_per_million: Decimal | None
    read_at: AwareDatetime


class ModelPriceTable(BaseModel):
    """The rows of the table that one run needs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prices: tuple[ModelTablePrice, ...]
