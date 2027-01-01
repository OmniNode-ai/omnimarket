# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The question and the answer of the plan choice for a customer's key (OMN-26688)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.routing.byok_plan_detection import ModelByokPlanDetection


class ModelByokPlanChoiceRequest(BaseModel):
    """The plan that the person named, if any, and what the provider said of the key."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    named: str | None
    detection: ModelByokPlanDetection


class ModelByokPlanChoice(BaseModel):
    """The plan the key goes under. ``None`` when nobody named one and none was found."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: str | None
    #: What the caller refuses if a customer may not use it, in this order: a plan that
    #: the provider's answers name as barred, then ``plan``.
    to_check: tuple[str, ...]
    #: The model that was tried on this plan, or ``None`` when none was.
    model: str | None
    #: Whether this plan's own address said that credit is missing.
    lacks_credit: bool
