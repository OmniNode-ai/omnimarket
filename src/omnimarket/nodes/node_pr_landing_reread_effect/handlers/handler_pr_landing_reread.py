# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Once per interval, ask for one reading of every landing row that is due (OMN-28437).

A held or parked pull request gets no event when the reason for holding it ends,
so something has to look again. As the tick-driven schedule nodes do, this
handler acts only on the one tick that opens an interval window and keeps no
work between ticks: every other tick of the interval asks for nothing. A command
is named by the row's key and the number of the interval.

A consumer group that does not exist yet can start at the oldest tick the broker
keeps. A tick as old as the interval or older is skipped, and the interval last
read is remembered for that test alone, so tens of thousands of old ticks cost
one reading of the settings store and no reading of the rows. A current tick
reads the setting again.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
)
from omnimarket.handlers.pr_landing_reading_due import (
    interval_number,
    reading_is_due,
)
from omnimarket.handlers.pr_landing_reading_setting import load_reading_interval
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.model_pr_landing_reading_due import (
    ModelPrLandingReadingDueRequest,
)
from omnimarket.models.model_pr_landing_reconcile_command import (
    ModelPrLandingReconcileCommand,
)
from omnimarket.models.model_runtime_tick_schedule import ModelRuntimeTickScheduleConfig
from omnimarket.nodes.node_pr_landing_reread_effect.handlers.pr_landing_reading_rows import (
    read_reading_rows,
)

NODE_NAME = "node_pr_landing_reread_effect"

RowReader = Callable[[], Awaitable[list[Mapping[str, Any]]]]

_SETTING_REFUSALS = ScheduledOverlayRefusalLatch(NODE_NAME)


def _command_if_due(
    row: Mapping[str, Any], window: datetime, interval: timedelta
) -> ModelPrLandingReconcileCommand | None:
    payload = json.loads(row["payload_json"])
    landing = payload.get("landing")
    read_at = payload.get("head_checks_read_at")
    due = reading_is_due(
        ModelPrLandingReadingDueRequest(
            state=landing["state"] if landing else "UNSEEN",
            effect_in_flight=bool(row["in_flight"]),
            last_read_at=datetime.fromisoformat(read_at) if read_at else None,
            now=window,
            interval=interval,
        )
    )
    if not due:
        return None
    return ModelPrLandingReconcileCommand.model_validate(
        {
            "repository": payload["repository"],
            "pr_number": payload["pr_number"],
            "requested_at": window,
            "tick_id": f"{payload['landing_key']}@{interval_number(window, interval)}",
        }
    )


class HandlerPrLandingReread:
    """Tick in, at most one reconcile command per row and interval out."""

    def __init__(
        self,
        *,
        rows: RowReader = read_reading_rows,
        reading_interval: Callable[[], timedelta] = load_reading_interval,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._rows = rows
        self._reading_interval = reading_interval
        self._clock = clock
        self._last_interval: timedelta | None = None

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    async def handle(
        self, request: ModelRuntimeTick
    ) -> list[ModelPrLandingReconcileCommand]:
        age = self._clock() - request.now
        if self._last_interval is not None and age >= self._last_interval:
            return []
        try:
            interval = self._reading_interval()
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            _SETTING_REFUSALS.refuse(exc)
            return []
        _SETTING_REFUSALS.recovered()
        self._last_interval = interval
        # A tick this old says nothing about what is due now.
        if age >= interval:
            return []
        window = ModelRuntimeTickScheduleConfig(
            workflow=NODE_NAME, interval_seconds=int(interval.total_seconds())
        ).due_window(
            request.now,
            request.tick_interval_ms,
            scheduled_at=request.scheduled_at,
        )
        if window is None:
            return []
        commands = (
            _command_if_due(row, window, interval) for row in await self._rows()
        )
        return [command for command in commands if command is not None]

    async def handle_async(self, request: ModelRuntimeTick) -> ModelHandlerOutput[None]:
        """Runtime entrypoint: the commands as publishable handler output."""
        events = await self.handle(request)
        return ModelHandlerOutput.for_effect(
            input_envelope_id=uuid4(),
            correlation_id=request.correlation_id,
            handler_id=NODE_NAME,
            events=tuple(events),
        )


__all__: list[str] = ["NODE_NAME", "HandlerPrLandingReread"]
