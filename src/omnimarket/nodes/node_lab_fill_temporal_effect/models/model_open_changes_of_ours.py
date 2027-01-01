# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the read of our own open changes (OMN-28116)."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict

#: The settings record of the node that opens our changes.
WRITE_LOGINS_RECORD: Final[str] = "node_github_repo_write_effect"


class ModelDeclaredWriteLogins(BaseModel):
    """The one key read of that record."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    comment_author_logins: tuple[str, ...] = ()


class ModelOpenChangesOfOursRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The PR watcher's state file on this host; empty when none is declared.
    snapshot: str = ""


class ModelOpenChangeOfOurs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str
    repo: str
    #: The title and the head branch, where a change names its ticket.
    names: str


class ModelOpenChangesOfOurs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    changes: tuple[ModelOpenChangeOfOurs, ...] = ()
    #: Open changes of bots that were not judged, because no write login is declared.
    bots_unjudged: int = 0
    #: Entries of the snapshot that are no record of a change.
    unreadable: int = 0


__all__: list[str] = [
    "ModelOpenChangeOfOurs",
    "ModelOpenChangesOfOurs",
    "ModelOpenChangesOfOursRequest",
]
