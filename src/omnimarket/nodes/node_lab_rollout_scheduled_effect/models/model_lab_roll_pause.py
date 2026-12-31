# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded pause of one roll and the question whether a stopped roll may pause (OMN-28116)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelRoll


class ModelLabRollPause(BaseModel):
    """A roll whose rollout wait ran out with no failed runtime; the next run applies it, or a newer build, again.

    ``paused_at`` is the first pause, which the bound counts from.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    roll: ModelRoll
    paused_at: AwareDatetime


class ModelLabRollPauseRequest(BaseModel):
    """How a roll stopped: the apply command's error, or the failed check's notes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str
    apply_error: str | None = None
    check_detail: str | None = None


class ModelLabRollPauseResult(BaseModel):
    """``waited`` is true when the stop is only a rollout wait that ran out. ``failed`` names the failed runtimes
    then, and is ``None`` when they cannot be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    waited: bool
    failed: tuple[str, ...] | None = ()


__all__: list[str] = [
    "ModelLabRollPause",
    "ModelLabRollPauseRequest",
    "ModelLabRollPauseResult",
]
