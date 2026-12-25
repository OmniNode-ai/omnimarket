# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerAskDoneCheckSchedule: the runtime tick sends the standing ask done checks once per interval (OMN-27026).

node_ask_done_check_effect owns no schedule and nothing else published its request topic. Once per
``config.ask_done_check.schedule.interval_seconds`` the one tick whose clock falls in the window returns
``ask-done-check-requested`` carrying the standing asks the contract's ``config.ask_done_check.standing_asks``
declares, which the runtime publishes on the effect's command topic. Every other tick returns None. The
decision reads only the tick and the contract, so the handler holds no state and a restart cannot repeat a
window (the stateless-slot idiom of node_lab_job_check_schedule_compute).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.model_ask_done_check_request import (
    ModelAskDoneCheckRequest,
    ModelAskToCheck,
)
from omnimarket.models.model_runtime_tick_schedule import (
    ModelRuntimeTickScheduleConfig,
    scheduled_fire,
)

_CONTRACT = Path(__file__).parents[1] / "contract.yaml"


@lru_cache(maxsize=1)
def _block() -> dict[str, object]:
    data = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    block = data["config"]["ask_done_check"]
    if not isinstance(block, dict):
        raise ValueError(f"{_CONTRACT}: config.ask_done_check is not a mapping")
    return block


def schedule_config() -> ModelRuntimeTickScheduleConfig:
    return ModelRuntimeTickScheduleConfig.model_validate(_block()["schedule"])


def standing_asks() -> tuple[ModelAskToCheck, ...]:
    asks = _block()["standing_asks"]
    if not isinstance(asks, list):
        raise ValueError(
            f"{_CONTRACT}: config.ask_done_check.standing_asks is not a list"
        )
    return tuple(ModelAskToCheck.model_validate(ask) for ask in asks)


class HandlerAskDoneCheckSchedule:
    """COMPUTE handler: tick in, the standing ask done checks out once per interval (read only, no ledger row)."""

    def __init__(
        self,
        config: ModelRuntimeTickScheduleConfig | None = None,
        asks: tuple[ModelAskToCheck, ...] | None = None,
    ) -> None:
        self._cfg = config or schedule_config()
        self._asks = asks if asks is not None else standing_asks()

    def handle(self, request: ModelRuntimeTick) -> ModelAskDoneCheckRequest | None:
        fire = scheduled_fire(
            self._cfg,
            now=request.now,
            scheduled_at=request.scheduled_at,
            tick_interval_ms=request.tick_interval_ms,
            tick_id=request.tick_id,
            scheduler_id=request.scheduler_id,
        )
        if fire is None:
            return None
        return ModelAskDoneCheckRequest(asks=self._asks, write=False)


__all__: list[str] = ["HandlerAskDoneCheckSchedule", "schedule_config", "standing_asks"]
