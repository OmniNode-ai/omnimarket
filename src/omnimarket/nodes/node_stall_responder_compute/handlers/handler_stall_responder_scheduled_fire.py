# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerStallResponderScheduledFire: the runtime tick decides when the stall responder is due (OMN-26438).

The tick route of node_stall_responder_compute. The one tick that opens an interval window of
``config.stall_responder.schedule`` returns that window's fire, which the runtime publishes on the
node's terminal topic; every other tick returns None, which the runtime treats as no output. The
decision reads only the tick, so the handler holds no state and stays pure (omnimarket.models
.model_runtime_tick_schedule).
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.model_runtime_tick_schedule import (
    ModelRuntimeTickScheduleConfig,
    ModelScheduledFire,
    scheduled_fire,
)

_CONTRACT = Path(__file__).parents[1] / "contract.yaml"

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def schedule_config() -> ModelRuntimeTickScheduleConfig:
    data = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    return ModelRuntimeTickScheduleConfig.model_validate(
        data["config"]["stall_responder"]["schedule"]
    )


class HandlerStallResponderScheduledFire:
    """COMPUTE handler: tick in, the due window's fire out, nothing for every other tick."""

    def __init__(self, config: ModelRuntimeTickScheduleConfig | None = None) -> None:
        self._cfg = config or schedule_config()

    def handle(self, request: ModelRuntimeTick) -> ModelScheduledFire | None:
        fire = scheduled_fire(
            self._cfg,
            now=request.now,
            scheduled_at=request.scheduled_at,
            tick_interval_ms=request.tick_interval_ms,
            tick_id=request.tick_id,
            scheduler_id=request.scheduler_id,
        )
        if fire is not None:
            # The runtime logs no line per tick dispatch; this is the one line per opened window
            # that the runtime log is read back for.
            logger.info(
                "stall_responder fire fire_id=%s window_start=%s interval_seconds=%d",
                fire.fire_id,
                fire.window_start.isoformat(),
                fire.interval_seconds,
            )
        return fire


__all__: list[str] = ["HandlerStallResponderScheduledFire", "schedule_config"]
