# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The branch pin of the lab namespace and the result of one branch deploy (OMN-27589).

A branch deploy puts one omnimarket head on the lab namespace and pins it there until ``until``; while the pin is in
force the scheduled rollout rolls nothing, and once it lapses the next run rolls the namespace back to the newest
merge build. ``release`` ends a pin early the same way.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelLabBranchPin(BaseModel):
    """The branch tag the namespace holds, the merge build it was layered on and when the hold ends."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    tag: str = Field(min_length=1)
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    base_tag: str = Field(min_length=1)
    pinned_at: datetime
    until: datetime


class EnumBranchDeployVerdict(StrEnum):
    """How one branch deploy or release ended."""

    DEPLOYED = "deployed"
    ROLLED_BACK = "rolled_back"
    RELEASED = "released"
    REFUSED = "refused"
    FAILED = "failed"


class ModelLabBranchWorkload(BaseModel):
    """One Deployment that runs the declared runtime image: the tag it runs and whether all its replicas are ready."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    tag: str
    replicas: int
    ready: int
    updated: int


class ModelLabBranchDeployResult(BaseModel):
    """What one branch deploy or release did and read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumBranchDeployVerdict
    namespace: str
    from_tag: str = ""
    to_tag: str = ""
    sha: str = ""
    head: str = ""
    dev_tip: str = ""
    merge_base: str = ""
    dev_commits_absent: int | None = None
    until: datetime | None = None
    workloads: tuple[ModelLabBranchWorkload, ...] = ()
    ready_status: int | None = None
    detail: str = ""
    # "written" when the STATUS row landed, "not-written" when it did not (the cause is in status_row_error).
    status_row: Literal["written", "not-written"] = "not-written"
    status_row_error: str = ""


__all__: list[str] = [
    "EnumBranchDeployVerdict",
    "ModelLabBranchDeployResult",
    "ModelLabBranchPin",
    "ModelLabBranchWorkload",
]
