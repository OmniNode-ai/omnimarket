# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list of every node contract of one repository at one named commit (OMN-28527).

``paths`` are the contract paths the commit's tree holds. The list is complete only when every one of them was
read and parsed; a path that was not is named in ``unreadable`` and the list is partial. An unread list has no
paths and never reads as "nothing there". Entries carry public contract fields only, no source text.
"""

from __future__ import annotations

import hashlib
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumListStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNREAD = "unread"


class ModelContractListRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(pattern=r"^[a-z0-9_.-]+$")
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class ModelContractEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    node: str
    description: str = ""


class ModelContractList(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    commit: str
    status: EnumListStatus
    paths: tuple[str, ...] = ()
    entries: tuple[ModelContractEntry, ...] = ()
    unreadable: tuple[str, ...] = ()
    error: str = ""

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()


__all__ = [
    "EnumListStatus",
    "ModelContractEntry",
    "ModelContractList",
    "ModelContractListRequest",
]
