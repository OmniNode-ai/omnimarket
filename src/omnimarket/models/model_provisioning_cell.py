# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The change contract's ``provisioning:`` cell and the verdict of reading it (OMN-27465).

A change that moves a reader onto the settings or secret store declares the
store keys it needs and, for each, a read command that answers one word and
never prints the value.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumProvisioningAnswer(StrEnum):
    """What one read of one store key answered."""

    FOUND = "FOUND"
    NOT_FOUND = "NOT_FOUND"
    #: The read failed or answered something else. Presence is unproven.
    UNREADABLE = "UNREADABLE"


class ModelProvisioningRead(BaseModel):
    """The raw outcome of one read command. Held only long enough to classify."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    stdout: str = Field(default="", repr=False)


class ModelProvisioningKey(BaseModel):
    """One declared store key, its read command and, once read, the answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., min_length=1)
    read_command: str = Field(..., min_length=1)
    answer: EnumProvisioningAnswer | None = None


class ModelProvisioningVerdict(BaseModel):
    """Every declared key with its answer; refuses unless every key is FOUND."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    keys: tuple[ModelProvisioningKey, ...] = ()

    @property
    def refused_keys(self) -> tuple[str, ...]:
        return tuple(
            k.key for k in self.keys if k.answer is not EnumProvisioningAnswer.FOUND
        )

    @property
    def passed(self) -> bool:
        return not self.refused_keys
