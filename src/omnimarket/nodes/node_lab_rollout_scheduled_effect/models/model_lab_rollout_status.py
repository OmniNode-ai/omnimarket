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
    STALE_PINS = "stale_pins"
    ALARM_RESOLVED = "alarm_resolved"
    MERGED_NOT_RUNNING = "merged_not_running"
    HELD = "held"
    PAUSED = "paused"


class ModelRolloutCheck(BaseModel):
    """The sign-in and the answer check after a roll."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    signin_ok: bool
    answer_ok: bool
    detail: str = ""


class ModelDeploymentReadiness(BaseModel):
    """The readiness of one Deployment the roll's apply would wait on (OMN-27589).

    ``available`` and ``progressing`` are the Deployment's Available and Progressing conditions; ``None`` when the
    Deployment reports no such condition. ``reason`` is the one line the STATUS row quotes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    ready_replicas: int
    desired_replicas: int
    available: bool | None = None
    progressing: bool | None = None
    reason: str = ""

    @property
    def is_ready(self) -> bool:
        return (
            self.ready_replicas >= self.desired_replicas and self.available is not False
        )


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
    "ModelDeploymentReadiness",
    "ModelRolloutCheck",
    "ModelRolloutStatusRow",
]
