# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where a fenced lab lane may write besides its own folders, per host, as the settings store holds it (OMN-28167).

The write fence of the lane guard node reads the overlay ``lane_write_fence`` on each host. A host with no row runs its
lanes unfenced and says so, which is how a host is switched off. The paths live in the store; none stands here.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

HostName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
StoredPath = Annotated[str, StringConstraints(min_length=1)]
# written out in full: a variable would be read from the environment of the command being fenced
SocketPath = Annotated[str, StringConstraints(pattern=r"^/[^$]+$")]
ProfileName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]


class ModelLaneWriteFenceHost(BaseModel):
    """One host's shared folders and the folder its lanes' temp folders are made under."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    writable: list[StoredPath] = Field(
        min_length=1,
        description="Folders or files every lane of the host may write. $VAR is the lane's own; {lane} is its name.",
    )
    temp_root: StoredPath = Field(
        description="A short folder that holds one temp folder per running lane."
    )
    system_drive: StoredPath = Field(
        description="A path on the host's system drive. Nothing is started while a path it may write lies on that drive."
    )
    closed_sockets: list[SocketPath] = Field(
        min_length=1,
        description="Local service sockets a fenced command must not reach. Nothing is started while one can be.",
    )
    socket_profile: ProfileName | None = Field(
        default=None,
        description="A loaded AppArmor profile the command is moved into, which denies those sockets.",
    )
    install_in_serve: bool = Field(
        default=False,
        description="True: the serve unit installer writes ONEX_LANE_WRITE_FENCE into this host's serve environment.",
    )


class ModelLaneWriteFenceOverlay(BaseModel):
    """The ``lane_write_fence`` record: host name to its row. A host that is not listed has no fence."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    hosts: dict[HostName, ModelLaneWriteFenceHost]


__all__ = ["ModelLaneWriteFenceHost", "ModelLaneWriteFenceOverlay"]
