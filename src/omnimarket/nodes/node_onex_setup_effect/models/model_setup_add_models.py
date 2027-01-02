# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models added in the onex TUI, and their key offered for the cloud too (OMN-27629 AC16)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from rich.text import Text

__all__ = [
    "ModelSetupAddModels",
    "ModelSetupCloudKey",
    "ModelSetupCloudKeys",
    "ModelSetupModelsAdded",
]


class ModelSetupAddModels(BaseModel):
    """One `onex models add` or `add-model`. The key goes on stdin only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    #: The provider's name for people.
    label: str
    #: A provider's own servers, not one the person runs: the cloud can reach it.
    hosted: bool
    argv: tuple[str, ...]
    #: The models chosen now; ``argv`` also names those the provider had before.
    models: tuple[str, ...]
    key: SecretStr | None = Field(default=None, exclude=True, repr=False)


class ModelSetupCloudKey(BaseModel):
    """A provider's key that passed its test with ``models``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    label: str
    models: tuple[str, ...]
    key: SecretStr = Field(exclude=True, repr=False)


class ModelSetupModelsAdded(BaseModel):
    """How it ended."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    lines: tuple[Text, ...]
    #: The models are stored, whatever their test said.
    saved: bool
    #: Stored, and no model's test failed.
    ok: bool
    #: What the command said about the cloud (OMN-28737).
    in_cloud: tuple[str, ...] = ()
    #: The key to offer for the cloud too; None when there is none to offer.
    for_cloud: ModelSetupCloudKey | None = None


class ModelSetupCloudKeys(BaseModel):
    """The keys to offer for the cloud, one after the other."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    keys: tuple[ModelSetupCloudKey, ...]
