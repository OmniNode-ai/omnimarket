# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How much a guarded lane may hold in its own folders, per host, as the settings store holds it (OMN-28680).

The size check of the lane guard node reads the overlay ``lane_disk_limits`` on each host. A host with no row runs its
lanes without a size limit, which is how a host is switched off. The numbers live in the store; none stands here.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

HostName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]


class ModelLaneDiskLimit(BaseModel):
    """One host's limit: the size a lane's own folders may reach, and the share of it at which the lane is told."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    limit_gib: int = Field(gt=0)
    warn_percent: int = Field(gt=0, lt=100)
    runs_dirs: list[Annotated[str, StringConstraints(min_length=1)]] = Field(
        min_length=1,
        description="The folders that hold one run folder per lane; $VAR is the host's.",
    )


class ModelLaneDiskLimitsOverlay(BaseModel):
    """The ``lane_disk_limits`` record: host name to limit. A host that is not listed has none."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    hosts: dict[HostName, ModelLaneDiskLimit]


__all__ = ["ModelLaneDiskLimit", "ModelLaneDiskLimitsOverlay"]
