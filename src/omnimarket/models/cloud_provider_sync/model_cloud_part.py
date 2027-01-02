# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How the cloud part of a change of models ended (OMN-28737)."""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.models.cloud_provider_sync.enum_cloud_sync import EnumCloudSyncStatus

__all__ = ["AS_DATA", "AS_DATA_FOR", "ModelCloudPart"]

#: A hidden flag. In a terminal the command prints plain lines about the cloud. For the TUI,
#: which must tell them from the rest of stderr, they come as one line of data.
AS_DATA: Final = "--cloud-part-as-data"
#: The commands that change a provider's models, and what the TUI adds to them.
AS_DATA_FOR: Final[dict[tuple[str, ...], tuple[str, ...]]] = {
    ("models", "add"): (AS_DATA,),
    ("models", "add-model"): (AS_DATA,),
    ("models", "first"): (AS_DATA,),
    ("models", "reorder"): (AS_DATA,),
    ("models", "remove"): (AS_DATA,),
}


class ModelCloudPart(BaseModel):
    """What the person reads about it, and what a later undo must know."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Tells this line of data from the other lines of a command.
    kind: Literal["onex_cloud_part"] = "onex_cloud_part"
    lines: tuple[str, ...] = ()
    #: The environment in use at the change; empty when the cloud part did not get to it.
    environment: str = ""
    #: DONE: the cloud has the models of this computer. NOT_KNOWN: they were sent without a
    #: clear answer. None: nothing of the kind is known.
    status: EnumCloudSyncStatus | None = None
