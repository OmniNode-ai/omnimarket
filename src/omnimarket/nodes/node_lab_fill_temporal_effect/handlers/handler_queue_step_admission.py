# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Admit a Temporal activity's lane queue step: refuse the second filler, else fence the queue by the step's attempt.

The cluster job fills the queue, so a Temporal step takes no line while that job exists or cannot be read. An admitted
step writes the queue through a store that knows its attempt. Two attempts of one run share a placer name, so the store
writes the attempt on every queue row it changes and changes no row a newer attempt of the same run has written; a row
with no attempt on it is the oldest. Admission first writes the attempt on every unstarted line the run already holds,
which takes those lines over. A line marked started is left as written, and no other attempt releases or unmarks it.
Only a Temporal activity names an attempt in its environment; any other caller keeps the store it came with.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from typing import Any, cast

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ModelStateChange,
    ProtocolFloorStateBulkReader,
    ProtocolFloorStateGroupWriter,
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.step_runner import (
    ENV_STEP_ATTEMPT,
    ENV_STEP_KEY,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_step_admission import (
    ModelQueueStepAdmission,
    ModelQueueStepAdmissionRequest,
)

# The work queue's own keys, spelled here because a handler imports no other handler; a test holds them equal.
INDEX_KEY = "workqueue:index"
LEASE_PREFIX = "workqueue:lease:"
STATE_LEASED = "leased"
# The queue's two steps in their order: every attempt of the later one outranks every attempt of the earlier.
STEP_RANKS = {"queue-plan": 1, "queue-place": 2}


def queue_argv(
    python: str, module: str, registry_root: str
) -> tuple[Sequence[str], Sequence[str]]:
    """The plan and launch step commands the schedule's plan carries."""
    root = ("--registry-root", registry_root)
    return (
        (python, "-m", module, "queue-plan", *root),
        (python, "-m", module, "queue-place", *root),
    )


class _FencedStore:
    """The queue's store as one attempt of one run writes it."""

    def __init__(
        self, store: ProtocolFloorStateStore, run: str, rank: list[int]
    ) -> None:
        self._store = store
        self._run = run
        self._mine = {"run": run, "rank": rank}

    def load(self, key: str) -> Any:
        return self._store.load(key)

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        if not key.startswith(LEASE_PREFIX):
            return self._store.compare_and_set(
                key, expected_version, new_version, payload
            )
        fenced = self._fenced(key, expected_version, payload)
        return fenced is not None and self._store.compare_and_set(
            key, expected_version, new_version, fenced
        )

    def compare_and_set_many(self, changes: Sequence[ModelStateChange]) -> bool:
        """A group write under the same rule: one queue row it may not change stops the whole group."""
        if not isinstance(self._store, ProtocolFloorStateGroupWriter):
            raise TypeError("queue-store-writes-no-group")
        kept: list[ModelStateChange] = []
        for change in changes:
            if change.key.startswith(LEASE_PREFIX):
                fenced = self._fenced(
                    change.key, change.expected_version, change.payload
                )
                if fenced is None:
                    return False
                change = change.model_copy(update={"payload": fenced})
            kept.append(change)
        return self._store.compare_and_set_many(tuple(kept))

    def _fenced(self, key: str, expected_version: int, payload: str) -> str | None:
        """The queue row this attempt writes over ``key``, or None when it may not write it."""
        read = self._store.load(key)
        if read.version != expected_version:
            return None
        current = json.loads(read.payload) if read.payload else {}
        row = json.loads(payload)
        stamp = current.get("run_attempt")
        if stamp and stamp["run"] == self._run and stamp["rank"] > self._mine["rank"]:
            return None
        if "started_at" in current:
            mark = current.get("started_by") or {
                "run": current.get("holder"),
                "rank": [0, 0],
            }
            unmarks = "started_at" not in row and current.get("state") == STATE_LEASED
            if unmarks and mark["run"] == self._run and mark != self._mine:
                return None
            if "started_at" in row:
                row["started_by"] = mark
        elif "started_at" in row:
            row["started_by"] = self._mine
        row["run_attempt"] = self._mine
        return json.dumps(row)


class _FencedBulkStore(_FencedStore):
    """The same over a store that reads many keys at once, so the queue still reads it at once."""

    def __init__(
        self, store: ProtocolFloorStateBulkReader, run: str, rank: list[int]
    ) -> None:
        super().__init__(cast(ProtocolFloorStateStore, store), run, rank)
        self._bulk = store

    def load_many(self, keys: Sequence[str]) -> Any:
        return self._bulk.load_many(keys)


class HandlerQueueStepAdmission:
    def handle(
        self, request: ModelQueueStepAdmissionRequest
    ) -> ModelQueueStepAdmission:
        attempt = request.env.get(ENV_STEP_ATTEMPT, "")
        step = STEP_RANKS.get(request.verb)
        if not attempt or step is None:
            return ModelQueueStepAdmission(store=request.store)
        declared = request.config["second_filler"]
        timeout = float(request.config["lane_rows"]["timeout_seconds"])
        if reading := self._job_reading(declared["read_argv"], request.env, timeout):
            return ModelQueueStepAdmission(
                store=request.store,
                refused=(
                    f"second-filler-refused: the cluster job {declared['job']} that fills the lane queue "
                    f"{reading}; this Temporal worker takes no line"
                ),
            )
        run = request.env.get(ENV_STEP_KEY, "").rpartition("/")[0]
        rank = [step, int(attempt)]
        fenced = (
            _FencedBulkStore(request.store, run, rank)
            if isinstance(request.store, ProtocolFloorStateBulkReader)
            else _FencedStore(request.store, run, rank)
        )
        self._take_over(fenced, run)
        return ModelQueueStepAdmission(store=fenced)

    @staticmethod
    def _job_reading(
        argv: Sequence[str], env: Mapping[str, str], timeout: float
    ) -> str:
        """Empty when the read answered that there is no such job; else what stands against taking a line."""
        try:
            read = subprocess.run(
                [str(part) for part in argv],
                capture_output=True,
                text=True,
                env=dict(env),
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"is unreadable ({type(exc).__name__}), counted as existing"
        if read.returncode != 0:
            return f"is unreadable (exit {read.returncode}), counted as existing"
        return "exists" if read.stdout.strip() else ""

    @staticmethod
    def _take_over(store: _FencedStore, run: str) -> None:
        index = store.load(INDEX_KEY).payload
        keys = [LEASE_PREFIX + str(item) for item in json.loads(index or "[]")]
        read = (
            store.load_many(keys)
            if isinstance(store, _FencedBulkStore)
            else {key: store.load(key) for key in keys}
        )
        for key, held in read.items():
            row = json.loads(held.payload) if held.payload else {}
            if (
                row.get("state") == STATE_LEASED
                and row.get("holder") == run
                and "started_at" not in row
            ):
                # Refused when a newer attempt has the line or the row moved: both leave it to its writer.
                store.compare_and_set(key, held.version, held.version + 1, held.payload)
