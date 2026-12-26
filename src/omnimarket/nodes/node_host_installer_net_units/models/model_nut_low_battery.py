# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""When a lab host on battery stops itself, as the settings store holds it (OMN-28167)."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelNutLowBatteryHost(BaseModel):
    """One host's limits. On battery and under either one, the host stops itself.

    ``stop_seconds`` is the time the host needs from that decision to its power-off, under load. The runtime limit
    must hold it twice, because the unit's estimate is only an estimate and is read some seconds late.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    charge_low_percent: int = Field(gt=0, lt=100)
    runtime_low_seconds: int = Field(gt=0)
    stop_seconds: int = Field(gt=0)

    @model_validator(mode="after")
    def _limit_holds_the_stop_twice(self) -> Self:
        if self.runtime_low_seconds < 2 * self.stop_seconds:
            raise ValueError("runtime_low_seconds is less than twice stop_seconds")
        return self


class ModelNutLowBatteryOverlay(BaseModel):
    """The limits of every host that monitors its own UPS. A host not listed here is refused at install."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: Annotated[tuple[ModelNutLowBatteryHost, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _hosts_named_once(self) -> Self:
        names = [h.name for h in self.hosts]
        if len(names) != len(set(names)):
            raise ValueError("a host is declared once")
        return self


__all__ = ["ModelNutLowBatteryHost", "ModelNutLowBatteryOverlay"]
