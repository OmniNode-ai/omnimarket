# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports the recovery orchestrator reads through (OMN-27484)."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from omnimarket.models.commitment import (
    ModelCommitmentLedgerRequest,
    ModelCommitmentLedgerResult,
    ModelCommitmentRules,
)
from omnimarket.models.model_lab_work_unit import (
    ModelHostCapacityAdvertisement,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelCapture,
    ModelPromise,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery_deferred import (
    ModelSessionRecoveryDeferredRequest,
)


class ProtocolCaptureReader(Protocol):
    """Every operator capture since a time, verbatim, oldest first (RC.3)."""

    def captures(self, since: datetime) -> tuple[ModelCapture, ...]: ...


class ProtocolPromiseReader(Protocol):
    """A lane's un-ACKed promises with due and overdue marks (RC.5)."""

    def promises(self, lane: str, now: datetime) -> tuple[ModelPromise, ...]: ...


class ProtocolCommitmentLedger(Protocol):
    """The commitment ledger handler, as far as the promise reader uses it."""

    def handle(
        self, request: ModelCommitmentLedgerRequest
    ) -> ModelCommitmentLedgerResult: ...


class ProtocolCommitmentSource(Protocol):
    """The ledger lines and commitment rules the promise reader judges."""

    def ledger_lines(self) -> Sequence[str]: ...
    def rules(self) -> ModelCommitmentRules: ...


class ProtocolDeferredPlacement(Protocol):
    """What the deferred phase reads from a placement decision."""

    @property
    def placed(self) -> bool: ...
    @property
    def host_name(self) -> str: ...
    def describe(self) -> str: ...


class ProtocolDeferredLabWorkCaller(Protocol):
    """The shared lab-work caller, as far as the deferred phase uses it."""

    async def start(self) -> None: ...
    async def collect(self, window: float) -> list[ModelHostCapacityAdvertisement]: ...
    def place(
        self,
        *,
        need_tools: tuple[str, ...] = (),
        only_host: str | None = None,
        repo: str = "",
    ) -> ProtocolDeferredPlacement: ...
    async def dispatch(
        self, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt: ...


class ProtocolDeferredUnitRunner(Protocol):
    """Runs one deferred unit as lab work and returns its items (OMN-27485)."""

    async def run(
        self,
        name: str,
        brief: str,
        model: str,
        request: ModelSessionRecoveryDeferredRequest,
        timeout_seconds: float,
    ) -> tuple[str, ...]: ...


class ProtocolRecoveryMessageSink(Protocol):
    """Appends one ledger row over the bus; the same request id lands once."""

    async def send(
        self, row: str, *, lane: str, request_id: UUID, timeout_seconds: float
    ) -> tuple[bool, str]: ...


__all__ = [
    "ProtocolCaptureReader",
    "ProtocolCommitmentLedger",
    "ProtocolCommitmentSource",
    "ProtocolDeferredLabWorkCaller",
    "ProtocolDeferredPlacement",
    "ProtocolDeferredUnitRunner",
    "ProtocolPromiseReader",
    "ProtocolRecoveryMessageSink",
]
