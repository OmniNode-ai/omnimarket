# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A session's lanes and settings read from the bus-side records, not a session directory (OMN-26316).

Lane lines come from lane_work_workflow rows (the fold of onex.evt.omnimarket.lane-work-transition.v1);
the session.env settings come from one record in the overlay store, ``session_env.<session lane>``.
A host with no session directory reads both, so no file on one machine feeds a reader.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from omnibase_core.enums.enum_lane_work_state import EnumLaneWorkState
from omnibase_core.types import JsonType
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.protocols.protocol_session_lane_rows import ProtocolSessionLaneRows

SESSION_ENV_OVERLAY_PREFIX = "session_env."

__all__ = ["SESSION_ENV_OVERLAY_PREFIX", "SessionRecordReader", "lane_file_state"]


def lane_file_state(state: EnumLaneWorkState) -> str:
    """The lanes.txt state of a workflow state."""
    if state is EnumLaneWorkState.HANDED_OFF:
        return "handed-off"
    if state is EnumLaneWorkState.BLOCKED:
        return "terminal"
    return "dispatched"


class SessionRecordReader:
    """Lanes from the projection, settings from the overlay store."""

    def __init__(
        self, rows: ProtocolSessionLaneRows, store: ProtocolOverlayStore
    ) -> None:
        self._rows = rows
        self._store = store

    def lanes(self, session_lane: str) -> list[tuple[str, str]]:
        return [
            (r.workflow_id, lane_file_state(r.state))
            for r in self._rows.read_lane_rows(session_lane)
        ]

    def session_env(self, session_lane: str) -> list[str] | None:
        """``KEY=value`` lines, or ``None`` when the store holds no record for the session."""
        record = asyncio.run(
            self._store.read_current(SESSION_ENV_OVERLAY_PREFIX + session_lane)
        )
        if record is None:
            return None
        values = record.get("values")
        if not isinstance(values, Mapping):
            return None
        return [f"{k}={v}" for k, v in values.items()]

    async def write_session_env(self, session_lane: str, body: str) -> bool:
        values: dict[str, JsonType] = {}
        for line in body.splitlines():
            key, sep, val = line.partition("=")
            if sep:
                values[key] = val
        return await self._store.write_version(
            {
                "overlay_id": SESSION_ENV_OVERLAY_PREFIX + session_lane,
                "values": values,
            }
        )
