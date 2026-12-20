# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports the recovery orchestrator reads through (OMN-27484)."""

from datetime import datetime
from typing import Protocol

from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelCapture,
    ModelPromise,
)


class ProtocolCaptureReader(Protocol):
    """Every operator capture since a time, verbatim, oldest first (RC.3)."""

    def captures(self, since: datetime) -> tuple[ModelCapture, ...]: ...


class ProtocolPromiseReader(Protocol):
    """A lane's un-ACKed promises with due and overdue marks (RC.5)."""

    def promises(self, lane: str, now: datetime) -> tuple[ModelPromise, ...]: ...


__all__ = ["ProtocolCaptureReader", "ProtocolPromiseReader"]
