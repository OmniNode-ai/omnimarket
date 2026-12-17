# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The STATUS row of one lab rollout run and the sign-in and answer check (OMN-27589)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumRolloutVerdict(StrEnum):
    """How one rollout run ended."""

    ROLLED = "rolled"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"


class ModelRolloutCheck(BaseModel):
    """The sign-in and the answer check after a roll."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    signin_ok: bool
    answer_ok: bool
    detail: str = ""


class ModelRolloutStatusRow(BaseModel):
    """The one STATUS row a run writes: the from-tag, the to-tag and the verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str
    from_tag: str
    to_tag: str
    verdict: EnumRolloutVerdict
    at: datetime
    detail: str = ""


__all__: list[str] = [
    "EnumRolloutVerdict",
    "ModelRolloutCheck",
    "ModelRolloutStatusRow",
]
