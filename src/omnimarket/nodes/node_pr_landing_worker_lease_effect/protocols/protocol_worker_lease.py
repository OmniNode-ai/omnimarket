# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ports of the worker lease effect: the lease store, the detached start on a pool host and the companion producer."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelStartRecord,
)


@runtime_checkable
class ProtocolWorkerLeaseStore(Protocol):
    """Lease state lives in the settings store or the database, never in a file on one host."""

    def write_brief(self, lease_id: int, brief: dict[str, Any]) -> None: ...

    def find_resume_patch(
        self, short: str, head_sha: str, lease_id: int
    ) -> dict[str, Any] | None: ...

    def write_rebuild_receipt(self, key: str, receipt: dict[str, Any]) -> None: ...


@runtime_checkable
class ProtocolDetachedStarter(Protocol):
    """Writes the lease before the start and starts the worker detached on a pool host."""

    def start(self, lease_id: int, subject: str) -> ModelStartRecord: ...


@runtime_checkable
class ProtocolCompanionProducer(Protocol):
    """Delivers a companion rebuild request; returns (status, run id or reason)."""

    def deliver(self, action: dict[str, Any]) -> tuple[str, str]: ...
