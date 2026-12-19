# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The schedule declaration for the scheduled ledger outbox drain."""

from __future__ import annotations

from pydantic import ConfigDict, Field

from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)


class ModelLedgerOutboxDrainScheduleOverlay(ModelScheduleDeclaration):
    """The cadence of the drain plus what it drains.

    ``ledger_paths`` are the host's main ledger paths, ``lane_ledger_globs`` match the lane-private ledger copies; each
    ledger has its own bus outbox. ``publisher_argv`` is the publisher command the drain sends with. ``give_up_after_seconds``
    bounds the retries: an outbox whose oldest parked row is older is left as it is.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_paths: tuple[str, ...] = Field(min_length=1)
    lane_ledger_globs: tuple[str, ...] = ()
    publisher_argv: tuple[str, ...] = Field(min_length=1)
    host: str = ""
    lane: str = "outbox-drain"
    limit: int = Field(default=50, ge=1)
    give_up_after_seconds: int = Field(default=7200, gt=0)


__all__: list[str] = ["ModelLedgerOutboxDrainScheduleOverlay"]
