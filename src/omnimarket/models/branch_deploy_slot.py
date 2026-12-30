# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of one branch deploy onto an isolated pre-PR slot (OMN-24027).

An omnimarket pull request head never deploys to the shared dev lane: the orchestrator sends this request to the slot
effect, which acquires a slot, composes the head over the slot's runtime image, reads the slot's ``/ready`` answer and
descriptor, and releases the slot. The result carries what the slot reported, never a verdict on the head.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelBranchDeploySlotRequest(BaseModel):
    """One omnimarket pull request head to compose on a pre-PR slot."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    repo: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    pr_number: int = Field(ge=1)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    requested_by: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class ModelBranchDeploySlotReading(BaseModel):
    """What the slot reported after the head was composed on it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slot: int = Field(ge=1)
    ready: bool
    #: The commit the slot descriptor's composed block names (empty when the slot composed nothing).
    composed_commit: str = ""
    #: The composed image id the descriptor names.
    composed_image_id: str = ""


class ModelBranchDeploySlotResult(BaseModel):
    """How the slot route ended.

    ``read``: the slot was acquired, the head composed and the slot read; ``reading`` is set. ``refused``: the request
    named something that is not an open pull request of an org repository at that head, and no slot was acquired.
    ``failed``: a slot step failed; ``reading`` is set only when the slot was read before the failure.
    ``released`` is True when an acquired slot was released, and is False only when the release itself failed or no
    slot was ever acquired.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    status: Literal["read", "refused", "failed"]
    head_sha: str
    reading: ModelBranchDeploySlotReading | None = None
    released: bool = False
    detail: str = ""


__all__: list[str] = [
    "ModelBranchDeploySlotReading",
    "ModelBranchDeploySlotRequest",
    "ModelBranchDeploySlotResult",
]
