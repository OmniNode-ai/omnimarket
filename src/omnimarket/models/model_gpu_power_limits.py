# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The power limit of each GPU of a lab host, as the settings store holds it (OMN-28167)."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelGpuPowerLimitCard(BaseModel):
    """One card, named by its product name as nvidia-smi reports it, and the watts it is held to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    watts: int = Field(gt=0)


class ModelGpuPowerLimitHost(BaseModel):
    """The limits of one host's cards."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    cards: Annotated[tuple[ModelGpuPowerLimitCard, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _cards_named_once(self) -> Self:
        names = [card.name for card in self.cards]
        if len(names) != len(set(names)):
            raise ValueError("a card is declared once on its host")
        return self


class ModelGpuPowerLimitsOverlay(BaseModel):
    """The limits of every host whose cards are capped. A card not listed here is refused at install."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: Annotated[tuple[ModelGpuPowerLimitHost, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _hosts_named_once(self) -> Self:
        names = [host.name for host in self.hosts]
        if len(names) != len(set(names)):
            raise ValueError("a host is declared once")
        return self


__all__ = [
    "ModelGpuPowerLimitCard",
    "ModelGpuPowerLimitHost",
    "ModelGpuPowerLimitsOverlay",
]
