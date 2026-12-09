# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the landing priority overlay through (OMN-27100).

``landing_priority`` is the order the landing controller dispatches workers and merges in, highest first. It
names each of the five landing classes exactly once; the order of the list is the setting, so a change to the
list in the store changes the order with no code change. No secret lives here.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator

#: The five landing classes, the names a PR's ``landing_class`` and the setting use.
LANDING_CLASSES: tuple[str, ...] = (
    "red_base_fix",
    "shared_red",
    "delegation_customer",
    "infra_unblocker",
    "other",
)


class ModelLandingPriorityOverlay(BaseModel):
    """The ``landing_priority`` overlay document: the five classes, highest priority first."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    overlay_version: StrictStr
    ticket: StrictStr
    landing_priority: Annotated[list[StrictStr], Field(min_length=1)]

    @model_validator(mode="after")
    def _the_five_classes_once(self) -> ModelLandingPriorityOverlay:
        if sorted(self.landing_priority) != sorted(LANDING_CLASSES):
            raise ValueError(
                f"landing_priority must name each of {list(LANDING_CLASSES)} exactly once, got {self.landing_priority}"
            )
        return self


__all__ = ["LANDING_CLASSES", "ModelLandingPriorityOverlay"]
