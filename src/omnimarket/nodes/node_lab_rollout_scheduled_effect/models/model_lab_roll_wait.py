# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A recorded roll hold: the commit a namespace waits for, who holds it and until when (OMN-27589)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelLabRollWait(BaseModel):
    """While it is in force the scheduled rollout applies nothing to the namespace of its state directory.

    It ends once the newest build holds ``commit`` or at ``expires_at``. ``owner`` names the lane or person that
    recorded it and goes into a STATUS row, so it holds no pipe and no line break.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    owner: str = Field(pattern=r"^[A-Za-z0-9._:-]+$")
    expires_at: AwareDatetime


__all__: list[str] = ["ModelLabRollWait"]
