# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shape the settings store setter holds a ``node_host_installer_net_units`` record to (OMN-26424).

The installer's handler validates a unit in full when it plans it. A set refuses a unit that names no kind or no host.
"""

from pydantic import BaseModel, ConfigDict, Field


class ModelNetUnitRow(BaseModel):
    """One declared unit: its kind and the hosts that take it; every other key is the installer's to judge."""

    model_config = ConfigDict(frozen=True, extra="allow")

    kind: str = Field(min_length=1)
    hosts: tuple[str, ...] = Field(min_length=1)


class ModelNetUnitsOverlay(BaseModel):
    """The units of the net units record; the record's other keys are declared by their own settings."""

    model_config = ConfigDict(frozen=True, extra="allow")

    units: dict[str, ModelNetUnitRow]


__all__ = ["ModelNetUnitRow", "ModelNetUnitsOverlay"]
