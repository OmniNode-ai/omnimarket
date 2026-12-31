# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28808: a traffic stop holds delegation at the door until its end time.

The stop record is a ledger HOLD that names the contract's surface and an ``until=``
time. While it stands, a request of a held lane ends before any rung runs. A deployment
whose surface setting is empty reads nothing. A read that fails leaves the last reading
in force; before the first answer the request is served and the failure is logged.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_traffic_stop import (
    ModelTrafficStopConfig,
    ModelTrafficStopHold,
    ModelTrafficStopRequest,
    ModelTrafficStopVerdict,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_traffic_stop import (
        ContainerTrafficStop,
    )
    from omnimarket.nodes.node_work_ledger_reader_effect.adapters.bus_session_point_read import (
        ProtocolBusQueryClient,
    )

logger = logging.getLogger(__name__)

_KEY = "delegation_traffic_stop"


def stop_is_standing(hold: ModelTrafficStopHold, surface: str, now: datetime) -> bool:
    """Does this hold stand on ``surface`` at ``now``?

    False when the hold names another surface or none. An ``until`` is a UTC stamp
    like 2026-01-31T09:15:00Z: the stop stands only while ``now`` is before it, and is
    over at that instant and after. A hold with no ``until``, or one that cannot be
    parsed, stands. ``now`` is timezone aware.
    """
    if hold.surface is None or hold.surface != surface:
        return False
    if hold.until is None:
        return True
    try:
        until = datetime.fromisoformat(hold.until.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return True
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return now < until


def stop_holds_lane(
    caller_lane: str | None, holder_lane: str, passed_prefixes: tuple[str, ...]
) -> bool:
    """Is a request of ``caller_lane`` held by a stop that ``holder_lane`` placed?

    False when there is no caller lane, when it is the holder's own lane (exact match),
    or when it starts with one of ``passed_prefixes``. Every other lane is held.
    """
    if caller_lane is None:
        return False
    if caller_lane == holder_lane:
        return False
    if any(caller_lane.startswith(prefix) for prefix in passed_prefixes):
        return False
    return True


def reading_is_due(
    attempted_at: datetime | None, now: datetime, max_age_seconds: int
) -> bool:
    """Must the holds be read again?

    True when there was no attempt yet, and when ``max_age_seconds`` or more have
    passed since ``attempted_at``. Otherwise False.
    """
    if attempted_at is None:
        return True
    return (now - attempted_at).total_seconds() >= max_age_seconds


def holds_from_answer(answer: dict[str, object]) -> tuple[ModelTrafficStopHold, ...]:
    """The holds of the ledger's ``holds`` answer, each validated as ModelTrafficStopHold.

    ``answer["holds"]`` is a list of mappings (keys hold_id, by, surface, until and
    others the model ignores). An answer with no ``holds`` key, or whose ``holds`` is
    not a list, is not a reading: raise ValueError. An empty list gives an empty tuple.
    Validate each item with ``ModelTrafficStopHold.model_validate``.
    """
    if "holds" not in answer:
        raise ValueError("answer has no 'holds' key")
    holds = answer["holds"]
    if not isinstance(holds, list):
        raise ValueError("answer['holds'] is not a list")
    return tuple(ModelTrafficStopHold.model_validate(item) for item in holds)


async def _read_holds(
    client: ProtocolBusQueryClient, config: ModelTrafficStopConfig
) -> tuple[ModelTrafficStopHold, ...]:
    """Read the full surface before replacing the last good snapshot."""
    holds: list[ModelTrafficStopHold] = []
    seen_cursors: set[str] = set()
    request: dict[str, object] = {"query": "holds", "surface": config.surface}
    while True:
        answer = await client.query(request, timeout_s=config.read_timeout_seconds)
        holds.extend(holds_from_answer(answer))
        next_cursor = answer.get("next_cursor")
        if next_cursor is None:
            return tuple(holds)
        if (
            not isinstance(next_cursor, str)
            or not next_cursor
            or next_cursor in seen_cursors
        ):
            raise ValueError("invalid next_cursor")
        seen_cursors.add(next_cursor)
        request = {"query": "holds", "surface": config.surface, "cursor": next_cursor}


@dataclass(eq=False)
class HandlerTrafficStop:
    """Answer whether a standing stop holds one caller lane."""

    container: ContainerTrafficStop
    _config: ModelTrafficStopConfig | None = field(init=False, default=None)
    _holds: tuple[ModelTrafficStopHold, ...] = field(init=False, default=())
    _attempted_at: datetime | None = field(init=False, default=None)
    _refresh_lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)

    async def _refresh(self, config: ModelTrafficStopConfig) -> None:
        async with self._refresh_lock:
            if not reading_is_due(
                self._attempted_at,
                self.container.clock(),
                config.reading_max_age_seconds,
            ):
                return
            try:
                async with (
                    asyncio.timeout(config.read_timeout_seconds),
                    self.container.client_factory() as client,
                ):
                    holds = await _read_holds(client, config)
                self._holds = holds
            except Exception as exc:
                logger.warning(
                    "traffic stop reading failed (%s), keeping %d hold(s)",
                    type(exc).__name__,
                    len(self._holds),
                )
            self._attempted_at = self.container.clock()

    async def handle(self, request: ModelTrafficStopRequest) -> ModelTrafficStopVerdict:
        """The refusal of a request a standing stop holds, else an empty verdict."""
        # The settings store's record, else the contract's block, read once.
        if self._config is None:
            self._config = load_store_setting(
                _KEY,
                ModelTrafficStopConfig,
                None,
                default=self.container.declared,
            )
        config = self._config
        if not config.surface:
            return ModelTrafficStopVerdict()
        await self._refresh(config)
        now = self.container.clock()
        for hold in self._holds:
            if stop_is_standing(hold, config.surface, now) and stop_holds_lane(
                request.caller_lane, hold.by, config.passed_lane_prefixes
            ):
                return ModelTrafficStopVerdict(
                    refusal=(
                        f"{_KEY}: hold_id={hold.hold_id} by={hold.by} "
                        f"surface={hold.surface} until={hold.until}; delegation is "
                        "stopped until then, so no rung was run (OMN-28808)"
                    )
                )
        return ModelTrafficStopVerdict()


__all__ = ["HandlerTrafficStop"]
