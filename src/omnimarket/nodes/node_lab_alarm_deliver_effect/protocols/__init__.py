# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of node_lab_alarm_deliver_effect: the alert channel, the ledger and the episode state."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.models.lab_alarm_delivery import (
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.models.model_unit_failure_alarm import (
    ModelUnitLog,
)


class ProtocolAlarmChannel(Protocol):
    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        """Post one alarm message; a failure is a receipt that says so, never a silent return."""
        ...


class LedgerAppendError(Exception):
    """The ledger host refused or could not take the row; the message names why."""


class ProtocolAlarmLedger(Protocol):
    def append(self, *, request_id: str, row: str) -> str:
        """Append one row under ``request_id``. Returns ``accepted`` or ``duplicate``; raises LedgerAppendError."""
        ...


class LedgerReadError(Exception):
    """The ledger could not be read (unreadable, stale or not moved); the message names why."""


class ProtocolAlarmLedgerReader(Protocol):
    def has_friction_since(
        self, *, friction_class: str, condition: str, subject: str, since: datetime
    ) -> bool:
        """True when a FRICTION row of this class, condition and subject is on the ledger at or after ``since``.

        Raises LedgerReadError when the ledger could not be read: an unread ledger is never an empty one.
        """
        ...


class FiveWhysStartError(Exception):
    """The five whys lane could not be started; the message names why."""


class ProtocolFiveWhysStarter(Protocol):
    def start(self, *, lane: str, ticket: str, brief: str) -> None:
        """Start one lane on the brief; raises FiveWhysStartError."""
        ...


class ProtocolDeliveryStateStore(Protocol):
    def load(self) -> dict[str, Any]:
        """The episode state (``active``, ``ledger_last_row``, ``ledger_pending``), empty when there is none."""
        ...

    def save(self, state: Mapping[str, Any]) -> None: ...


class ProtocolDeliveryProbeBus(Protocol):
    """The delivery's command and completed topics, as a caller of the running member sees them."""

    async def request(
        self, request: ModelLabAlarmDeliveryRequest, *, timeout_s: float
    ) -> ModelLabAlarmDeliveryResult | None:
        """Publish the request and return its completed result, or None when none came in time."""
        ...

    async def publish(self, request: ModelLabAlarmDeliveryRequest) -> None:
        """Publish a request without waiting for its result."""
        ...


class ProtocolProbePost(Protocol):
    """The probe's own test post in the channel, addressed by the message reference."""

    def exists(self, message_ts: str) -> bool | None:
        """Whether the channel returns the message; None when it could not be read."""
        ...


class ProtocolUnitLog(Protocol):
    def read(
        self,
        *,
        unit: str,
        error_log: Path | None,
        invocation_id: str,
        mark: int | None,
        tail_bytes: int,
    ) -> ModelUnitLog:
        """The ended run's lines, from ``mark`` in the unit's error log or from the journal."""
        ...


__all__ = [
    "FiveWhysStartError",
    "LedgerAppendError",
    "LedgerReadError",
    "ProtocolAlarmChannel",
    "ProtocolAlarmLedger",
    "ProtocolAlarmLedgerReader",
    "ProtocolDeliveryProbeBus",
    "ProtocolDeliveryStateStore",
    "ProtocolFiveWhysStarter",
    "ProtocolProbePost",
    "ProtocolUnitLog",
]
