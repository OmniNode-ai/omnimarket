# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports the handler uses when the runtime wires none: an in-memory store and a starter that starts nothing.

A pool host's starter and the settings-store or database lease store are injected by the runtime; with these defaults a
dispatch_worker action answers spawn-failed rather than starting a process from a host that was not placed.
"""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelStartRecord,
)


class InMemoryWorkerLeaseStore:
    def __init__(self) -> None:
        self.briefs: dict[int, dict[str, Any]] = {}
        self.receipts: dict[str, dict[str, Any]] = {}

    def write_brief(self, lease_id: int, brief: dict[str, Any]) -> None:
        self.briefs[lease_id] = brief

    def find_resume_patch(
        self, short: str, head_sha: str, lease_id: int
    ) -> dict[str, Any] | None:
        return None

    def write_rebuild_receipt(self, key: str, receipt: dict[str, Any]) -> None:
        self.receipts[key] = receipt


class UnwiredStarter:
    def start(self, lease_id: int, subject: str) -> ModelStartRecord:
        return ModelStartRecord(spawn_error="no detached starter wired for a pool host")
