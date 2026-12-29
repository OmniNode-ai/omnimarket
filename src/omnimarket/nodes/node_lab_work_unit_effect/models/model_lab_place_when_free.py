# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A placement that waits for a free host (OMN-21470)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabPlaceWhenFreeRequest(BaseModel):
    """The unit to place, the advertisement window and whether it may wait."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Seconds to listen before the first judgement.
    window_seconds: float = Field(ge=0)
    #: One advertisement cadence: the pace of judging again while waiting.
    cadence_seconds: int = Field(ge=1)
    #: False for a caller that only reads the placement: it is answered at once.
    wait: bool = True
    repo: str = ""
    kind: str = "other"
    max_load_per_core: float | None = None
    min_free_bytes: int | None = None
    test_environment_repo: str = ""
    need_tools: tuple[str, ...] = ()
    only_host: str | None = None
    avoid_hosts: tuple[str, ...] = ()
    read_only: bool = False


__all__ = ["ModelLabPlaceWhenFreeRequest"]
