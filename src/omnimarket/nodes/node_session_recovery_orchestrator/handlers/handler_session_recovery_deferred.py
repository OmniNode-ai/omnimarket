# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recovery orchestrator's deferred phase (OMN-27485): one MSG to the session lane.

The units of the contract's ``deferred`` section run together, each bounded by what
is left of ``deliver_within_minutes`` after the delivery reserve. A unit that fails
or overruns is named in the MSG; it never stops the MSG. The request id is derived
from the lane and the compaction, so a second run of one compaction lands once.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, uuid5

from omnimarket.handlers.ledger_row_grammar import CONSENT_MARKERS
from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery_deferred import (
    ModelDeferredConfig,
    ModelDeferredUnitResult,
    ModelSessionRecoveryDeferredRequest,
    ModelSessionRecoveryDeferredResult,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolDeferredUnitRunner,
    ProtocolRecoveryMessageSink,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
UNIT_RUNNER_PROTOCOL: type[Any] = ProtocolDeferredUnitRunner
MESSAGE_SINK_PROTOCOL: type[Any] = ProtocolRecoveryMessageSink
_ID_NAMESPACE = uuid5(NAMESPACE_URL, "onex:session-recovery:deferred")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _clean(text: str, limit: int) -> str:
    """One pipe-free line a MSG row may carry: a message is never consent-shaped."""
    text = " ".join(text.split()).replace("|", "/").replace('"', "'")
    for marker in CONSENT_MARKERS:
        text = text.replace(marker, marker.lower().replace(" ", "-"))
    return text[:limit]


class HandlerSessionRecoveryDeferred:
    """Run the deferred units and deliver their one MSG: ``handle(request) -> result``."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _config(self) -> ModelDeferredConfig:
        config: ModelDeferredConfig = self._container.get_service(ModelDeferredConfig)
        return config

    @property
    def _runner(self) -> ProtocolDeferredUnitRunner:
        runner: ProtocolDeferredUnitRunner = self._container.get_service(
            UNIT_RUNNER_PROTOCOL
        )
        return runner

    @property
    def _sink(self) -> ProtocolRecoveryMessageSink:
        sink: ProtocolRecoveryMessageSink = self._container.get_service(
            MESSAGE_SINK_PROTOCOL
        )
        return sink

    async def handle(
        self, request: ModelSessionRecoveryDeferredRequest
    ) -> ModelSessionRecoveryDeferredResult:
        config = self._config
        deadline = request.compacted_at + timedelta(
            minutes=config.deliver_within_minutes
        )
        budget = (
            deadline - datetime.now(UTC)
        ).total_seconds() - config.delivery_reserve_seconds
        units = tuple(
            await asyncio.gather(
                *(self._run_unit(name, request, budget) for name in config.units)
            )
        )

        now = datetime.now(UTC).strftime(_STAMP)
        msg_id = f"{now}-{config.sender_lane}"
        row = " | ".join(
            [
                now,
                "MSG",
                f"from={config.sender_lane}",
                f"to={request.session_lane}",
                f"id={msg_id}",
                self._text(request, units),
            ]
        )
        request_id = uuid5(
            _ID_NAMESPACE, f"{request.session_lane}:{request.compaction_id}"
        )
        delivered, detail = False, ""
        for _attempt in range(2):
            delivered, detail = await self._sink.send(
                row,
                lane=config.sender_lane,
                request_id=request_id,
                timeout_seconds=config.delivery_reserve_seconds,
            )
            if delivered:
                break
        return ModelSessionRecoveryDeferredResult(
            delivered=delivered,
            within_deadline=delivered and datetime.now(UTC) <= deadline,
            msg_id=msg_id,
            row=row,
            units=units,
            detail=detail,
        )

    async def _run_unit(
        self,
        name: str,
        request: ModelSessionRecoveryDeferredRequest,
        budget: float,
    ) -> ModelDeferredUnitResult:
        if budget <= 0:
            return ModelDeferredUnitResult(
                name=name,
                status="failed",
                failure="no time left before the delivery deadline",
            )
        try:
            brief = self._config.unit_briefs[name].format(
                session_lane=request.session_lane,
                window_from=request.window_from.astimezone(UTC).strftime(_STAMP),
            )
            items = await asyncio.wait_for(
                self._runner.run(name, brief, request.unit_model, request, budget),
                budget,
            )
        except TimeoutError:
            return ModelDeferredUnitResult(
                name=name, status="failed", failure=f"timed out after {budget:.0f} s"
            )
        # Any failure of a unit is reported by name in the MSG, never raised past it.
        except Exception as exc:
            return ModelDeferredUnitResult(
                name=name, status="failed", failure=f"{type(exc).__name__}: {exc}"
            )
        return ModelDeferredUnitResult(name=name, status="ok", items=items)

    def _text(
        self,
        request: ModelSessionRecoveryDeferredRequest,
        units: tuple[ModelDeferredUnitResult, ...],
    ) -> str:
        limit = self._config.item_max_chars
        shown_max = self._config.max_items_per_unit
        parts = []
        for unit in units:
            if unit.status == "failed":
                parts.append(f"{unit.name} FAILED: {_clean(unit.failure, limit)}")
                continue
            part = f"{unit.name} ({len(unit.items)} items)"
            if unit.items:
                shown = [f'"{_clean(i, limit)}"' for i in unit.items[:shown_max]]
                part += ": " + "; ".join(shown)
            if len(unit.items) > shown_max:
                part += f"; {len(unit.items) - shown_max} more not shown"
            parts.append(part)
        return (
            f"session recovery, deferred phase, compaction "
            f"{_clean(request.compaction_id, limit)}. " + " / ".join(parts)
        )


__all__ = ["HandlerSessionRecoveryDeferred"]
