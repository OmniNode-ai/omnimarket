# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rewrite an installed Temporal schedule from the running code (OMN-27594).

A schedule keeps its action's argument as it was at write time, so a plan built from newer code does not run until the
schedule is written again. A workflow node's worker calls this at start.
"""

from __future__ import annotations

from dataclasses import replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from temporalio.client import Schedule, ScheduleUpdate, ScheduleUpdateInput


class EnumScheduleRefresh(StrEnum):
    REFRESHED = "refreshed"
    NOT_INSTALLED = "not_installed"


async def refresh_installed_schedule(
    client: Any, schedule_id: str, schedule: Schedule
) -> EnumScheduleRefresh:
    """Replace the installed schedule with ``schedule``, keeping the state the server holds (paused, note, remaining
    actions). A schedule that was never installed is not created. Any other server error is raised."""
    from temporalio.client import ScheduleUpdate
    from temporalio.service import RPCError, RPCStatusCode

    def _update(current: ScheduleUpdateInput) -> ScheduleUpdate:
        return ScheduleUpdate(
            schedule=replace(schedule, state=current.description.schedule.state)
        )

    try:
        await client.get_schedule_handle(schedule_id).update(_update)
    except RPCError as exc:
        if exc.status is RPCStatusCode.NOT_FOUND:
            return EnumScheduleRefresh.NOT_INSTALLED
        raise
    return EnumScheduleRefresh.REFRESHED
