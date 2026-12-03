# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lane stall event becomes one ledger MSG to the orchestrator (OMN-19998)."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.contract_topics import contract_topic
from omnimarket.nodes.node_work_progress_alert_effect.models.model_lane_stall_detected import (
    ModelLaneStallDetected,
)
from omnimarket.nodes.node_work_progress_alert_effect.models.model_lane_stall_noticed import (
    EnumLaneStallOutcome,
    ModelLaneStallNoticed,
)

logger = logging.getLogger(__name__)
_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"
_APPEND_SUFFIX = "work-ledger-append-requested.v1"
SENDER_LANE = "lane-stall-watch"
ADDRESSEE = "orchestrator-31d9-swarm"
_TEXT_LIMIT = 300
_UNSAFE = re.compile(r"[|\r\n\t]")
_SPACES = re.compile(r" {2,}")


def _cell(value: str) -> str:
    """One pipe-free, single-line cell."""
    return _SPACES.sub(" ", _UNSAFE.sub(" ", value)).strip()


class HandlerLaneStallNotice:
    """A stall is one MSG row under one request id, so a redelivery appends nothing twice.

    The request id is derived from the lane and the time of its newest row: a lane that stays
    silent re-announces the same stall until it writes a row, and the ledger sees one MSG; a lane
    that writes and goes silent again gives a new newest row and a new MSG.
    """

    def __init__(
        self,
        *,
        event_publisher: Callable[[str, bytes], None] | None = None,
        contract_path: Path | None = None,
    ) -> None:
        self._publisher = event_publisher
        self._append_topic = contract_topic(
            contract_path or _CONTRACT_PATH, "publish_topics", _APPEND_SUFFIX
        )
        self._noticed: set[str] = set()

    def handle(self, request: ModelLaneStallDetected) -> ModelLaneStallNoticed:
        stamp = request.newest_row_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        request_id = uuid5(NAMESPACE_URL, f"onex:lane-stall:{request.lane}:{stamp}")
        if str(request_id) in self._noticed:
            return ModelLaneStallNoticed(
                outcome=EnumLaneStallOutcome.DUPLICATE,
                lane=request.lane,
                request_id=request_id,
            )
        text = _cell(request.newest_row_text)[:_TEXT_LIMIT]
        lane = _cell(request.lane)
        row = " | ".join(
            [
                f"{stamp} | MSG | from={SENDER_LANE}",
                f"id={stamp}-{SENDER_LANE}-{lane}",
                f"to={ADDRESSEE}",
                f"ticket={_cell(request.ticket)}",
                f"stalled-lane={lane}",
                f"host={_cell(request.host)}",
                f"minutes-silent={request.minutes_silent}",
                f"req={request_id}",
                "via=bus:lane-stall",
                f"Lane {lane} silent {request.minutes_silent} minutes on {_cell(request.host)}; "
                f"newest row at {stamp}: {text}",
            ]
        )
        publisher = self._publisher
        if publisher is None:
            return ModelLaneStallNoticed(
                outcome=EnumLaneStallOutcome.PUBLISH_FAILED,
                lane=request.lane,
                request_id=request_id,
                row=row,
                error="no event_publisher was injected; nothing was published",
            )
        append = ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=row,
            requested_by_lane=SENDER_LANE,
            requesting_host="lane-stall-bus",
            requested_at=request.newest_row_at,
        )
        try:
            publisher(self._append_topic, append.model_dump_json().encode())
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            logger.error("Lane stall MSG NOT published: lane=%s error=%s", lane, error)
            return ModelLaneStallNoticed(
                outcome=EnumLaneStallOutcome.PUBLISH_FAILED,
                lane=request.lane,
                request_id=request_id,
                row=row,
                error=error,
            )
        self._noticed.add(str(request_id))
        return ModelLaneStallNoticed(
            outcome=EnumLaneStallOutcome.NOTICED,
            lane=request.lane,
            request_id=request_id,
            row=row,
        )
