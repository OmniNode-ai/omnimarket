# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One question about one saved key: use it in the cloud too? (OMN-28737)"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_provider_sync import (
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
    """Whether the question about this very key was answered, or, with ``keep``, that it is."""

    environment: str
    team: str
    provider: str
    key: SecretStr = Field(exclude=True, repr=False)
    keep: bool = False


class ModelCloudKeyAnswered(_Frozen):
    answered: bool


class ModelCloudKeyOfferRequest(_Frozen):
    """A hosted provider's key that is saved on this computer, with its models in order."""

    provider: str
    models: tuple[str, ...] = ()
    key: SecretStr = Field(exclude=True, repr=False)


class ModelCloudKeyOffer(_Frozen):
    """What a person says yes or no to. ``listed.why`` is set when there is nothing to ask,
    because the cloud's keys were not read."""

    asked: ModelCloudKeyOfferRequest
    listed: ModelCloudProviderListResult
    #: This key was answered about before, for this account and environment.
    answered: bool = False
    question: str = ""
    #: The account, who uses the key, the key it replaces, and what cloud tasks use then.
    facts: tuple[str, ...] = ()


class ModelCloudProviderPlace(_Frozen):
    """One provider in a person's words."""

    provider: str
    label: str
    place: str


class ModelCloudProviderPlaces(_Frozen):
    """Every provider's place, with the line above them and the one below, if any."""

    title: str = ""
    places: tuple[ModelCloudProviderPlace, ...] = ()
    note: str = ""
