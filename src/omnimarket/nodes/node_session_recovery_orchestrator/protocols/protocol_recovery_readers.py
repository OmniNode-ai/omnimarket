# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed ports for the two readers the orchestrator composes and does not own.

The capture reader is plan task RC.3 and the due reader is RC.5 of the compaction recovery plan;
neither exists on the landing branch, so the orchestrator takes each through a port and the tests
bind fakes. A composition root binds the real readers when they land.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models.model_session_recovery import ModelCaptureItem, ModelPromiseItem


@runtime_checkable
class ProtocolCaptureReader(Protocol):
    """Every operator capture since a time, verbatim, oldest first."""

    def read_captures(self, since: str) -> tuple[ModelCaptureItem, ...]: ...


@runtime_checkable
class ProtocolDueReader(Protocol):
    """A lane's un-ACKed self-addressed messages with their due state."""

    def read_promises(self, lane: str, as_of: str) -> tuple[ModelPromiseItem, ...]: ...


__all__: list[str] = ["ProtocolCaptureReader", "ProtocolDueReader"]
