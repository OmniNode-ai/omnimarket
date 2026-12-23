# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Latch a missing-overlay refusal once per distinct cause (OMN-23587).

A scheduled effect that raises on every runtime tick replays the raise up to five times to the shared
runtime-tick topic, and every other consumer group logs a skip line per replay. The latch logs one ERROR
line per distinct cause and one INFO line when the overlay later appears, so a later-appearing overlay is
picked up on the next tick without a fresh log per replay.

The log line rotates away with the pod log, so each distinct cause also opens one row in the exception queue
(OMN-26636) naming the node, the overlay id and the cause. The queue holds one open row per node, overlay and
cause, so a replay or a restarted process adds none; the rows close when the settings load again.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.scheduled_overlay import ModelScheduledOverlayRefusal
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_emit,
    create_handler_exception_queue,
    create_handler_exception_resolve,
    exception_queue_state_dir,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionEmitRequest,
    ModelExceptionQueueRequest,
    ModelExceptionResolveRequest,
    ModelExceptionRow,
)

ALARM_CLASS = "scheduled-overlay-refused"


class ScheduledOverlayRefusalLatch:
    """Log a missing-overlay refusal once per distinct cause, and once on recovery."""

    def __init__(self, node_name: str, log: logging.Logger | None = None) -> None:
        self._node_name = node_name
        self._log = log if log is not None else logging.getLogger(__name__)
        self._latched: ModelScheduledOverlayRefusal | None = None
        # False until this process has closed (or found none of) the rows an earlier process left open.
        self._alarms_closed = False
        self._alarmed: set[str] = set()

    def refuse(
        self, error: NodeOverlayError | RuntimeError
    ) -> ModelScheduledOverlayRefusal | None:
        """Build the typed refusal; log one ERROR line and raise one alarm only when the cause is new."""
        refusal = ModelScheduledOverlayRefusal(
            node_name=self._node_name,
            error_type=type(error).__name__,
            detail=str(error),
        )
        self._raise_alarm(error, refusal)
        if self._latched is not None and (
            self._latched.error_type == refusal.error_type
            and self._latched.detail == refusal.detail
        ):
            return None
        self._latched = refusal
        self._log.error(
            "scheduled overlay refused: node=%s error_type=%s detail=%s",
            refusal.node_name,
            refusal.error_type,
            refusal.detail,
        )
        return refusal

    def recovered(self) -> bool:
        """Close the node's open alarms; clear a latched refusal and log one INFO line.

        False and silent when none is latched.
        """
        if self._latched is not None or not self._alarms_closed:
            self._close_alarms()
        if self._latched is None:
            return False
        self._latched = None
        self._log.info(
            "scheduled overlay recovered: node=%s",
            self._node_name,
        )
        return True

    def _raise_alarm(
        self,
        error: NodeOverlayError | RuntimeError,
        refusal: ModelScheduledOverlayRefusal,
    ) -> None:
        """One open row per node, overlay and cause; a failed write is retried on the next refusal."""
        if isinstance(error, NodeOverlayStoreUnansweredError):
            cause = "store-did-not-answer"
        elif isinstance(error, NodeOverlayNotFoundError):
            cause = "no-record"
        else:
            cause = "settings-refused"
        overlay_id = getattr(error, "overlay_id", None) or self._node_name
        key = f"node={self._node_name} overlay={overlay_id} cause={cause}"
        if key in self._alarmed:
            return
        try:
            result = create_handler_exception_emit().handle(
                ModelExceptionEmitRequest(
                    state_dir=exception_queue_state_dir(),
                    row=ModelExceptionRow(
                        cls=ALARM_CLASS,
                        key=key,
                        source=self._node_name,
                        evidence=f"{refusal.error_type}: {refusal.detail or cause}",
                        tried="loaded the node's settings on a runtime tick; the node did not run",
                        proposed_fix=f"make the settings store answer with a record of {overlay_id}",
                        decision=False,
                    ),
                    now=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
            )
        except Exception:  # the alarm must never stop the tick
            self._log.exception("scheduled overlay alarm not raised: %s", key)
            return
        if result.status == "refused":
            self._log.error("scheduled overlay alarm refused: %s", key)
            return
        self._alarmed.add(key)
        self._alarms_closed = False

    def _close_alarms(self) -> None:
        """Resolve every open row of this node; a failed close is retried on the next recovery."""
        try:
            directory = exception_queue_state_dir()
            if directory.is_dir():
                queue = create_handler_exception_queue().handle(
                    ModelExceptionQueueRequest(directory, "orchestrator")
                )
                for row in queue.rows:
                    if (
                        row.get("cls") == ALARM_CLASS
                        and row.get("source") == self._node_name
                    ):
                        create_handler_exception_resolve().handle(
                            ModelExceptionResolveRequest(
                                state_dir=directory,
                                id=str(row["id"]),
                                by=self._node_name,
                                how="the settings loaded again",
                                now=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            )
                        )
        except Exception:  # the close must never stop the tick
            self._log.exception(
                "scheduled overlay alarm not closed: node=%s", self._node_name
            )
            return
        self._alarmed.clear()
        self._alarms_closed = True
