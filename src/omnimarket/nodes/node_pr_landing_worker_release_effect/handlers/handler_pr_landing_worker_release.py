# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Release a landing worker lease and discard a worker result (OMN-27682).

Ported from the landing controller script's release step of the tick: note the engine limit, release the
lease and its worktree, write the cost row and, for a cause lease, relay the cause TERMINAL. The five writes run
in the controller's order under one idempotent key, `release:<lease_id>`; a repeat of a finished release writes
nothing. The discard operation moves a worker's result aside through the same store.
"""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_pr_landing_worker_release_effect.models.model_worker_release import (
    EnumWorkerReleaseOperation,
    ModelWorkerLeaseFact,
    ModelWorkerReleaseRequest,
    ModelWorkerReleaseResult,
)
from omnimarket.nodes.node_pr_landing_worker_release_effect.protocols.protocol_worker_release_store import (
    ProtocolWorkerReleaseStore,
)

CAUSE_PREFIX = "cause:"
WRITES = (
    "note_engine_limit",
    "mark_released",
    "remove_worktree",
    "append_cost_row",
    "relay_cause_terminal",
)


class InMemoryWorkerReleaseStore:
    """A store held in memory: the test double and the default for a node with no database bound."""

    def __init__(
        self, results: dict[int, Any] | None = None, fail_on: str = ""
    ) -> None:
        self.calls: list[str] = []
        self.results: dict[int, Any] = dict(results or {})
        self.discarded: dict[int, Any] = {}
        self.fail_on = fail_on
        self._done: set[str] = set()

    def _write(self, name: str) -> None:
        if name == self.fail_on:
            raise RuntimeError(f"{name} refused")
        self.calls.append(name)

    def release_done(self, key: str) -> bool:
        return key in self._done

    def record_release(self, key: str) -> None:
        self._done.add(key)

    def note_engine_limit(self, lease: ModelWorkerLeaseFact, now: str) -> None:
        self._write("note_engine_limit")

    def mark_released(self, lease_id: int, now: str) -> None:
        self._write("mark_released")

    def remove_worktree(self, lease_id: int) -> None:
        self._write("remove_worktree")

    def append_cost_row(self, lease: ModelWorkerLeaseFact, now: str) -> None:
        self._write("append_cost_row")

    def relay_cause_terminal(self, lease_id: int, now: str) -> None:
        self._write("relay_cause_terminal")

    def discard_result(self, lease_id: int) -> bool:
        if lease_id not in self.results:
            return False
        self.discarded[lease_id] = self.results.pop(lease_id)
        return True


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:200]


class HandlerPrLandingWorkerRelease:
    def __init__(self, store: ProtocolWorkerReleaseStore | None = None) -> None:
        self._store: ProtocolWorkerReleaseStore = store or InMemoryWorkerReleaseStore()

    def handle(self, request: ModelWorkerReleaseRequest) -> ModelWorkerReleaseResult:
        if request.operation is EnumWorkerReleaseOperation.DISCARD_RESULT:
            return self._discard(request)
        return self._release(request)

    def _discard(self, request: ModelWorkerReleaseRequest) -> ModelWorkerReleaseResult:
        base = {
            "kind": "discard_result",
            "lease_id": request.lease_id,
            "subject": request.subject,
            "head_sha": request.head_sha,
        }
        try:
            self._store.discard_result(request.lease_id)
        except Exception as exc:  # one action's failure never stops the others
            return ModelWorkerReleaseResult(**base, outcome="error", detail=_error(exc))
        return ModelWorkerReleaseResult(**base, outcome="discarded")

    def _release(self, request: ModelWorkerReleaseRequest) -> ModelWorkerReleaseResult:
        key = f"release:{request.lease_id}"
        lease = request.lease or ModelWorkerLeaseFact(lease_id=request.lease_id)
        base = {"kind": "release", "lease_id": request.lease_id, "idempotency_key": key}
        if self._store.release_done(key):
            return ModelWorkerReleaseResult(**base, outcome="released", replayed=True)
        store, done = self._store, []
        try:
            store.note_engine_limit(lease, request.now)
            done.append("note_engine_limit")
            store.mark_released(request.lease_id, request.now)
            done.append("mark_released")
            store.remove_worktree(request.lease_id)
            done.append("remove_worktree")
            store.append_cost_row(lease, request.now)
            done.append("append_cost_row")
            if lease.pr.startswith(CAUSE_PREFIX):
                store.relay_cause_terminal(request.lease_id, request.now)
                done.append("relay_cause_terminal")
            store.record_release(key)
        except Exception as exc:  # the release is retried whole next tick
            return ModelWorkerReleaseResult(
                **base, outcome="error", detail=_error(exc), writes=tuple(done)
            )
        return ModelWorkerReleaseResult(**base, outcome="released", writes=tuple(done))
