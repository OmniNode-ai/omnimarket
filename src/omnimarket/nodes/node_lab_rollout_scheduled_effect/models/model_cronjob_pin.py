# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One image a CronJob pins, and the alarm last raised about old pins (OMN-28116)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelCronJobPin(BaseModel):
    """The image and tag one CronJob of a namespace pins."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    cronjob: str = Field(min_length=1)
    image: str = Field(min_length=1)
    tag: str = Field(min_length=1)


class ModelPinAlarm(BaseModel):
    """The old pins the last alarm named, and when it was raised."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pins: tuple[str, ...]
    raised_at: datetime


__all__: list[str] = ["ModelCronJobPin", "ModelPinAlarm"]
