# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The failed-roll alarm a namespace holds until a roll succeeds (OMN-27589)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_rollout_status import (
    ModelRolloutStatusRow,
)


class ModelFailedRollAlarm(BaseModel):
    """The causes raised since the last rolled run, and the alarm text the channel has not yet taken."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    raised: tuple[str, ...] = ()
    raised_at: datetime | None = None
    unsent_cause: str | None = None
    unsent_text: str = ""
    #: The open episode: its first failed run, the latest alarm text, the last channel post and the last owner row,
    #: and the owner MSG row the ledger has not yet taken (OMN-28302).
    opened_at: datetime | None = None
    text: str = ""
    posted_at: datetime | None = None
    routed_at: datetime | None = None
    pending_row: str = ""
    pending_row_id: str = ""


class ModelFailedRollAlarmRequest(BaseModel):
    """The roll's STATUS row of one due run; ``None`` when the run wrote none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str
    row: ModelRolloutStatusRow | None
    at: datetime


class ModelFailedRollAlarmResult(BaseModel):
    """What could not be sent or written, empty when nothing is wrong."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    problem: str = ""


__all__: list[str] = [
    "ModelFailedRollAlarm",
    "ModelFailedRollAlarmRequest",
    "ModelFailedRollAlarmResult",
]
