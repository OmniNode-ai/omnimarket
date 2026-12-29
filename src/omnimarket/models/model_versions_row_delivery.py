# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts of one scheduled run, its delivery, and the request and result of the decision."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_versions_row_delivery import DeliveryState


class DeliveryFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    report_code: int
    row_present: bool
    command_present: bool
    host_present: bool
    receipt_status: str | None
    append_message: str | None
    asked_id: str | None
    receipt_id: str | None
    ended: str | None


class Delivery(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: DeliveryState
    reason: str
    delivered: bool


class ModelVersionsRowDeliveryComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: DeliveryFacts


class ModelVersionsRowDeliveryComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivery_of: Delivery
