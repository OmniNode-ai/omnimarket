# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the encrypted off-site copy of a database dump directory (OMN-28366)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")
#: The smallest part a multipart upload accepts, except the last one.
MIN_PART_BYTES = 5 * 1024 * 1024


class EnumOffsiteOutcome(StrEnum):
    COPIED = "copied"
    REFUSED_UNFINISHED_DUMP = "refused_unfinished_dump"
    WRITE_FAILED = "write_failed"


class ModelOffsiteOverlay(BaseModel):
    """The settings store record of the copy: deployment facts only, never a credential."""

    model_config = _FROZEN

    bucket: str = Field(min_length=3)
    region: str = Field(min_length=1)
    prefix: str = Field(pattern=r"^[a-z0-9][a-z0-9/-]*[a-z0-9]$")
    storage_class: str = Field(min_length=1)
    part_bytes: int = Field(ge=MIN_PART_BYTES)


class ModelOffsiteRequest(BaseModel):
    model_config = _FROZEN

    run_id: str = Field(pattern=r"^[0-9]{8}T[0-9]{6}Z$")
    source_dir: str


class ModelOffsiteObject(BaseModel):
    """One stored object: the size and digest are of the encrypted bytes that left this host."""

    model_config = _FROZEN

    name: str
    bytes: int = Field(ge=0)
    sha256: str


class ModelOffsiteResult(BaseModel):
    model_config = _FROZEN

    run_id: str
    outcome: EnumOffsiteOutcome
    detail: str = ""
    objects: tuple[ModelOffsiteObject, ...] = ()

    @property
    def ok(self) -> bool:
        return self.outcome is EnumOffsiteOutcome.COPIED

    @property
    def total_bytes(self) -> int:
        return sum(item.bytes for item in self.objects)
