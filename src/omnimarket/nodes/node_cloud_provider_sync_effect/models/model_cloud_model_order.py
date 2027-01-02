# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One provider's models here and in the cloud, in the order they are tried (OMN-28737)."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from omnimarket.models.cloud_provider_sync.enum_cloud_sync import (
    EnumCloudOrderState,
    EnumCloudSyncWhy,
)

__all__ = ["ModelCloudModelOrder", "ModelCloudModelOrderRequest"]


class ModelCloudModelOrderRequest(BaseModel):
    """The models here now, and the ones from before a change that was just made."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    here: tuple[str, ...]
    before: tuple[str, ...] = ()


class ModelCloudModelOrder(BaseModel):
    """Both lists. ``state`` is None and ``why`` says the reason when the cloud's one was
    not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    environment: str
    team_id: UUID | None
    here: tuple[str, ...]
    cloud: tuple[str, ...]
    #: None when the cloud's list was not read.
    in_cloud: bool | None
    api_key_ref: str | None
    #: The version of the cloud's list, which a change must name.
    version: int | None
    state: EnumCloudOrderState | None = None
    why: EnumCloudSyncWhy | None = None
