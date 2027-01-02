# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One question about one saved key: use it in the cloud too? (OMN-28737)"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from omnimarket.models.cloud_provider_sync.enum_cloud_sync import (
    EnumCloudSyncWhy,
)
from omnimarket.models.cloud_provider_sync.model_cloud_provider_sync import (
    ModelCloudProviderListResult,
)

__all__ = [
    "ModelCloudKeyAnswer",
    "ModelCloudKeyAnswered",
    "ModelCloudKeyOffer",
    "ModelCloudKeyOfferRequest",
    "ModelCloudProviderPlace",
    "ModelCloudProviderPlaces",
]


class _Frozen(BaseModel):
    # hide_input_in_errors: the error of a wrong request would show the key in it.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class ModelCloudKeyAnswer(_Frozen):
    """What is known about this very key: that its question was answered, or that a save of it was
    begun and nobody knows how it ended. Read, unless it is kept or dropped."""

    environment: str
    team_id: UUID
    provider: str
    key: SecretStr = Field(exclude=True, repr=False)
    about: Literal["question", "open_save"] = "question"
    keep: bool = False
    drop: bool = False


class ModelCloudKeyAnswered(_Frozen):
    answered: bool


class ModelCloudKeyOfferRequest(_Frozen):
    """A hosted provider's key that is saved on this computer, with its models in order."""

    provider: str
    models: tuple[str, ...] = ()
    key: SecretStr = Field(exclude=True, repr=False)
    #: The yes was given beforehand, so the key is sent right after the facts.
    agreed: bool = False


class ModelCloudKeyOffer(_Frozen):
    """What a person says yes or no to. ``why`` is set when there is nothing to ask, because the
    cloud's keys were not read or the cloud did not say whose cloud key this is."""

    asked: ModelCloudKeyOfferRequest
    listed: ModelCloudProviderListResult
    why: EnumCloudSyncWhy | None = None
    #: This key was answered about before, for this account and environment.
    answered: bool = False
    #: An earlier save of this key was begun, and nobody knows how it ended.
    open_save: bool = False
    question: str = ""
    #: The account, who uses the key, the key it replaces, and what cloud tasks use then.
    facts: tuple[str, ...] = ()


class ModelCloudProviderPlace(_Frozen):
    """One provider in a person's words."""

    provider: str
    label: str
    place: str
    here: bool
    #: None when the cloud's list was not read.
    in_cloud: bool | None
    #: Said when the models here are others, or in another order.
    differs: str = ""


class ModelCloudProviderPlaces(_Frozen):
    """Every provider's place, with the line above them and the one below, if any."""

    title: str = ""
    places: tuple[ModelCloudProviderPlace, ...] = ()
    note: str = ""
    #: False when the cloud does not say whose cloud key this is: no key can go there then,
    #: and no model order.
    account_told: bool = True
    #: The command that shows this list, for the environment it is from.
    command: str = ""
