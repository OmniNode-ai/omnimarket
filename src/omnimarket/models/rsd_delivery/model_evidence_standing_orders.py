# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The standing orders on one change: one current row per order identity."""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator

from omnimarket.models.rsd_delivery.model_evidence_reading import (
    ModelSourceReading,
    ReadingState,
)


class StandingOrderKind(StrEnum):
    """One closed set of the protocol."""

    stay_draft = "stay_draft"
    needs_key = "needs_key"


class ModelStandingOrder(BaseModel):
    """The newest revision of one order; source_id is stable over its revisions."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    repo: str
    number: int
    source_revision: str
    source_id: str
    kind: StandingOrderKind
    text: str
    given_at: AwareDatetime
    revoked: bool

    @model_validator(mode="after")
    def _names_itself(self) -> Self:
        for name in ("text", "source_id", "source_revision"):
            if not getattr(self, name).strip():
                raise ValueError(f"a standing order has an empty {name}")
        return self


class ModelStandingOrders(BaseModel):
    """A current snapshot, never a history; () means read and none stands."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    source: ModelSourceReading
    orders: tuple[ModelStandingOrder, ...] | None

    @model_validator(mode="after")
    def _one_row_per_identity(self) -> Self:
        if self.source.state is ReadingState.not_read and self.orders is not None:
            raise ValueError("orders of a source that was not read")
        if self.source.state is ReadingState.read and self.orders is None:
            raise ValueError("a source that was read gives its orders, () for none")
        identities = [order.source_id for order in self.orders or ()]
        if len(identities) != len(set(identities)):
            raise ValueError("two rows with one source_id")
        return self
