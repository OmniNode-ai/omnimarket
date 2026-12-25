# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The store the release node writes through: the settings store or the database, never a file on one host."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_pr_landing_worker_release_effect.models.model_worker_release import (
    ModelWorkerLeaseFact,
)


class ProtocolWorkerReleaseStore(Protocol):
    """Each write is idempotent on its own lease id; the release key marks the whole release complete."""

    def release_done(self, key: str) -> bool: ...

    def record_release(self, key: str) -> None: ...

    def note_engine_limit(self, lease: ModelWorkerLeaseFact, now: str) -> None: ...

    def mark_released(self, lease_id: int, now: str) -> None: ...

    def remove_worktree(self, lease_id: int) -> None: ...

    def append_cost_row(self, lease: ModelWorkerLeaseFact, now: str) -> None: ...

    def relay_cause_terminal(self, lease_id: int, now: str) -> None: ...

    def discard_result(self, lease_id: int) -> bool: ...
