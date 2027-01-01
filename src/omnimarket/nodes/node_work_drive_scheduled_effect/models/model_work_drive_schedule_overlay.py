# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay the work drive scheduled effect reads. Every value is declared; there is no default."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from omnimarket.models.ledger_read.model_ledger_read_route import (
    ModelCommandLedgerReadRoute,
    ModelFileLedgerReadRoute,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)


class ModelWorkDriveScheduleOverlay(ModelScheduleDeclaration):
    """The cadence of the pass, the window it reads and the words and repositories it judges by."""

    window_seconds: int = Field(gt=0)
    ended_with_draft: frozenset[str] = Field(min_length=1)
    repositories: tuple[str, ...] = Field(min_length=1)
    ledger_read: Annotated[
        ModelFileLedgerReadRoute | ModelCommandLedgerReadRoute,
        Field(discriminator="route"),
    ]
