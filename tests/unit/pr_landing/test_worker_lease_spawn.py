# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The detached landing-worker start, from the recorded controller rows (OMN-27680).

The controller's decision log was not readable on the host that wrote this test, so each row is built from the
controller code that writes it: the dispatch_worker branch of the shared-base effect (spawned, head-moved,
claim-refused) and the tick-budget deferral. One row per kind and outcome the recorded ticks 16464 to 16763
performed (dispatch_worker: spawned 692, head-moved 13, claim-refused 16, deferred 1). companion_rebuild was
recorded 0 times; its rows are built from the producer's deliver.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from omnimarket.nodes.node_pr_landing_worker_lease_effect.handlers.adapter_detached_worker import (
    DetachedWorkerStarter,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.handlers.handler_worker_lease import (
    PRODUCER_PROTOCOL,
    STARTER_PROTOCOL,
    STORE_PROTOCOL,
    HandlerWorkerLease,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelStartRecord,
    ModelWorkerLeaseRequest,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
MOVED = "b" * 40

# tick -> (the row's outcome, what the controller wrote in its detail cell)
RECORDED = [
    (16466, "spawned", "pid=4242"),
    (16467, "spawned", "pid=4243"),
    (
        16468,
        "head-moved",
        f"acme/widget#7 is at {MOVED[:10]}, not the {HEAD[:10]} this tick decided on; no worker starts on a superseded head",
    ),
    (
        16488,
        "head-moved",
        f"acme/widget#7 is at {MOVED[:10]}, not the {HEAD[:10]} this tick decided on; no worker starts on a superseded head",
    ),
    (
        16481,
        "claim-refused",
        "cause-held-same-base: the last attempt lane-x 2026-12-14T10:00:00Z failed failed on base cccccccccc; no worker until it moves",
    ),
    (
        16560,
        "claim-refused",
        "cause-held-same-base: the last attempt lane-x 2026-12-14T10:00:00Z failed failed on base cccccccccc; no worker until it moves",
    ),
    (16626, "deferred", "pipeline: tick budget"),
]


class FakeStore:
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


class FakeStarter:
    def __init__(self, pid: int | None = 4242, error: str = "") -> None:
        self.started: list[tuple[int, str]] = []
        self.pid, self.error = pid, error

    def start(self, lease_id: int, subject: str) -> ModelStartRecord:
        self.started.append((lease_id, subject))
        return ModelStartRecord(pid=self.pid, spawn_error=self.error)


def _handler(store: Any, starter: Any, producer: Any = None) -> HandlerWorkerLease:
    ports = {
        STORE_PROTOCOL: store,
        STARTER_PROTOCOL: starter,
        PRODUCER_PROTOCOL: producer,
    }
    container = MagicMock()
    container.get_service.side_effect = ports.__getitem__
    return HandlerWorkerLease(container)


def _request(tick: int, outcome: str, detail: str) -> ModelWorkerLeaseRequest:
    return ModelWorkerLeaseRequest.model_validate(
        {
            "operation": "dispatch_worker",
            "tick": tick,
            "subject": "acme/widget#7",
            "head_sha": HEAD,
            "lease_id": tick,
            "brief": {"head_sha": HEAD, "task": "fix red"},
            "live_head": MOVED if outcome == "head-moved" else HEAD,
            "claim_refused_why": detail if outcome == "claim-refused" else "",
            "defer_reason": detail if outcome == "deferred" else "",
        }
    )


@pytest.mark.parametrize(
    ("tick", "outcome", "detail"),
    RECORDED,
    ids=[f"spawn-{t}-{o}" for t, o, _ in RECORDED],
)
def test_spawn_row_matches_the_recorded_controller_row(
    tick: int, outcome: str, detail: str
) -> None:
    store, starter = (
        FakeStore(),
        FakeStarter(pid=int(detail.split("=")[1]) if outcome == "spawned" else None),
    )
    result = _handler(store, starter).handle(_request(tick, outcome, detail))
    assert result.row.kind == "dispatch_worker"
    assert result.row.outcome == outcome
    assert result.row.detail == detail
    assert (result.row.subject, result.row.head_sha, result.row.lease_id) == (
        "acme/widget#7",
        HEAD,
        tick,
    )
    started = bool(starter.started)
    assert started is (outcome == "spawned"), (
        "only a spawned row starts a detached worker"
    )
    assert (tick in store.briefs) is (outcome == "spawned"), (
        "only a spawned row writes the brief"
    )


def test_spawn_brief_carries_the_pr_brief_file_of_the_controller() -> None:
    store, starter = FakeStore(), FakeStarter()
    _handler(store, starter).handle(_request(16466, "spawned", "pid=4242"))
    brief = store.briefs[16466]
    assert {
        "brief",
        "short",
        "lease_id",
        "head_sha",
        "head_ref",
        "worker_input",
        "pr_title",
        "ladder_index",
        "open_check_fixes",
        "absent_required",
        "known_check_fixes",
        "resume_patch",
    } <= set(brief)
    assert brief["short"] == "acme/widget#7"
    assert brief["lease_id"] == 16466
    assert brief["resume_patch"] is None
    json.dumps(brief)


def test_spawn_failed_start_is_a_spawn_failed_row() -> None:
    result = _handler(FakeStore(), FakeStarter(pid=None, error="no such file")).handle(
        _request(16466, "spawned", "pid=1")
    )
    assert (result.row.outcome, result.row.detail) == ("spawn-failed", "no such file")


def test_spawn_companion_rebuild_refused_by_the_producer_records_the_receipt() -> None:
    class Producer:
        def deliver(self, action: dict[str, Any]) -> tuple[str, str]:
            return "failed", "producer refused"

    store = FakeStore()
    result = _handler(store, FakeStarter(), Producer()).handle(
        ModelWorkerLeaseRequest.model_validate(
            {
                "operation": "companion_rebuild",
                "tick": 16464,
                "subject": "acme/widget#7",
                "head_sha": HEAD,
                "rebuild_key": "k1",
            }
        )
    )
    assert (result.row.kind, result.row.outcome, result.row.detail) == (
        "companion_rebuild",
        "failed",
        "producer refused",
    )
    assert store.receipts["k1"] == {
        "key": "k1",
        "status": "failed",
        "why": "producer refused",
    }


def test_spawn_companion_rebuild_delivered_records_the_run_id() -> None:
    class Producer:
        def deliver(self, action: dict[str, Any]) -> tuple[str, str]:
            return "delivered", "run-9"

    store = FakeStore()
    result = _handler(store, FakeStarter(), Producer()).handle(
        ModelWorkerLeaseRequest.model_validate(
            {
                "operation": "companion_rebuild",
                "tick": 16464,
                "subject": "acme/widget#7",
                "head_sha": HEAD,
                "rebuild_key": "k1",
            }
        )
    )
    assert (result.row.outcome, result.row.detail) == ("delivered", "run-9")
    assert store.receipts["k1"] == {
        "key": "k1",
        "status": "delivered",
        "run_id": "run-9",
    }


def test_spawn_node_is_the_landing_workflow_step_with_its_own_command_topic() -> None:
    root = Path(__file__).resolve().parents[3] / "src" / "omnimarket"
    contract = (
        root / "nodes" / "node_pr_landing_worker_lease_effect" / "contract.yaml"
    ).read_text(encoding="utf-8")
    assert "onex.cmd.omnimarket.pr-landing-worker-lease-requested.v1" in contract


def test_spawn_starts_a_real_detached_process_under_a_lease(tmp_path: Path) -> None:
    script = "import os, pathlib; pathlib.Path('sid').write_text(str(os.getsid(0)))"
    worker = DetachedWorkerStarter(tmp_path, [sys.executable, "-c", script])
    result = _handler(worker, worker).handle(_request(16466, "spawned", "pid=0"))
    pid = int(result.row.detail.removeprefix("pid="))
    assert result.row.outcome == "spawned"
    directory = tmp_path / "workers" / "016466"
    # Popen may reap the child itself, so wait on what the worker writes, not on its pid.
    deadline = time.monotonic() + 30
    while not ((directory / "sid").is_file() and (directory / "sid").read_text()):
        assert time.monotonic() < deadline, (directory / "worker.log").read_text()
        time.sleep(0.05)
    lease = json.loads((directory / "lease.json").read_text(encoding="utf-8"))
    assert (lease["pid"], lease["pr"]) == (pid, "acme/widget#7")
    assert lease["argv"][-2:] == ["--lease-dir", str(directory)]
    assert json.loads((directory / "brief.json").read_text(encoding="utf-8"))["short"]
    assert (directory / "sid").read_text() == str(pid), "the worker leads its session"


def test_spawn_of_a_missing_worker_command_keeps_the_lease_and_fails(
    tmp_path: Path,
) -> None:
    worker = DetachedWorkerStarter(tmp_path, [str(tmp_path / "absent")])
    result = _handler(worker, worker).handle(_request(16466, "spawned", "pid=0"))
    assert result.row.outcome == "spawn-failed"
    lease = json.loads(
        (tmp_path / "workers" / "016466" / "lease.json").read_text(encoding="utf-8")
    )
    assert lease["pid"] is None
