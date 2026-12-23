# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing worker kill node (OMN-27681): the controller's kill_worker and kill_stray steps as one node.

The recorded controller ticks performed kill_worker 26 times (17 killed, 9 error) and kill_stray never. The per-tick
rows are not readable on the host that wrote these tests, so each case is built from the controller code that performs
the step: a killed row is ``termed=<n> killed=<n>``, an error row is ``<exception type>: <message>``, and one failed
action never stops the others.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.runtime.runtime_local import RuntimeLocal

from omnimarket.nodes.node_pr_landing_worker_kill_effect.handlers.handler_pr_landing_worker_kill import (
    HandlerPrLandingWorkerKill,
)
from omnimarket.nodes.node_pr_landing_worker_kill_effect.models.model_worker_kill import (
    ModelProcessEntry,
    ModelWorkerKillAction,
    ModelWorkerKillLease,
    ModelWorkerKillRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
NODE = "node_pr_landing_worker_kill_effect"
HOST = "worker-host"
TAG = "landing-lease-7-s42xabc"
OWN_PID = 50
OWN_PGID = 50


def _proc(
    pid: int, ppid: int, pgid: int, *tags: str, stat: str = "S"
) -> ModelProcessEntry:
    return ModelProcessEntry(
        pid=pid, ppid=ppid, pgid=pgid, stat=stat, tags=frozenset(tags)
    )


class FakeProcessTable:
    """A process table that records signals; TERM and KILL remove their target unless it is stubborn."""

    def __init__(
        self,
        procs: list[ModelProcessEntry],
        *,
        stubborn: frozenset[int] = frozenset(),
        denied: frozenset[int] = frozenset(),
        readable: bool = True,
    ) -> None:
        self.procs = {p.pid: p for p in procs}
        self.stubborn = stubborn
        self.denied = denied
        self.readable = readable
        self.signals: list[tuple[int, int]] = []

    def hostname(self) -> str:
        return HOST

    def own_pid(self) -> int:
        return OWN_PID

    def own_pgid(self) -> int:
        return OWN_PGID

    def read(self) -> list[ModelProcessEntry] | None:
        return list(self.procs.values()) if self.readable else None

    def group_alive(self, pgid: int) -> bool:
        return any(p.pgid == pgid for p in self.procs.values())

    def send(self, target: int, sig: int) -> None:
        if abs(target) in self.denied:
            raise PermissionError(1, "Operation not permitted")
        self.signals.append((target, sig))
        hit = [
            p.pid
            for p in self.procs.values()
            if (p.pid == target if target > 0 else p.pgid == -target)
        ]
        for pid in hit:
            if sig == signal.SIGKILL or pid not in self.stubborn:
                del self.procs[pid]

    def sleep(self, seconds: float) -> None:
        return None


def _handler(table: FakeProcessTable) -> HandlerPrLandingWorkerKill:
    handler = HandlerPrLandingWorkerKill()
    handler.process_table = table
    return handler


def _action(
    lease_id: int, pid: int, pgid: int, tag: str = TAG
) -> ModelWorkerKillAction:
    return ModelWorkerKillAction(
        lease_id=lease_id,
        subject=f"OmniNode-ai/omnimarket#{lease_id}",
        head_sha="a" * 40,
        lease=ModelWorkerKillLease(pid=pid, pgid=pgid, tag=tag),
    )


def _request(*kills: ModelWorkerKillAction, **kw: object) -> ModelWorkerKillRequest:
    return ModelWorkerKillRequest(
        correlation_id=uuid4(), worker_host=HOST, kills=kills, **kw
    )


def test_kill_worker_records_killed_for_the_group_and_its_descendants() -> None:
    table = FakeProcessTable(
        [
            _proc(100, 1, 100, TAG),
            _proc(101, 100, 100),
            _proc(102, 101, 102),
            _proc(900, 1, 900),
        ]
    )
    result = _handler(table).handle(_request(_action(7, 100, 100)))
    row = result.rows[0]
    assert (row.kind, row.outcome, row.lease_id) == ("kill_worker", "killed", 7)
    assert row.subject == "OmniNode-ai/omnimarket#7"
    assert row.detail == "termed=4 killed=0"
    assert set(table.procs) == {900}


def test_kill_escalates_to_sigkill_when_the_worker_survives_term() -> None:
    table = FakeProcessTable([_proc(100, 1, 100, TAG)], stubborn=frozenset({100}))
    result = _handler(table).handle(_request(_action(7, 100, 100), term_wait_s=0.5))
    assert result.rows[0].detail == "termed=2 killed=2"
    assert (-100, signal.SIGKILL) in table.signals
    assert table.procs == {}


def test_kill_error_is_recorded_and_the_next_kill_still_runs() -> None:
    table = FakeProcessTable(
        [_proc(100, 1, 100, TAG), _proc(200, 1, 200, "landing-lease-8-s42xdef")],
        denied=frozenset({100}),
    )
    result = _handler(table).handle(
        _request(_action(7, 100, 100), _action(8, 200, 200, "landing-lease-8-s42xdef"))
    )
    assert [r.outcome for r in result.rows] == ["error", "killed"]
    assert result.rows[0].detail.startswith("PermissionError:")


def test_kill_without_a_lease_file_signals_nothing() -> None:
    table = FakeProcessTable([_proc(100, 1, 100, TAG)])
    action = ModelWorkerKillAction(lease_id=7, subject="OmniNode-ai/omnimarket#7")
    result = _handler(table).handle(_request(action))
    assert result.rows[0].outcome == "no-lease-file"
    assert table.signals == []


def test_kill_with_an_unreadable_table_signals_the_recorded_group_only() -> None:
    table = FakeProcessTable([_proc(100, 1, 100, TAG)], readable=False)
    result = _handler(table).handle(_request(_action(7, 100, 100), term_wait_s=0.0))
    assert result.rows[0].outcome == "killed"
    assert table.signals == [(-100, signal.SIGTERM), (-100, signal.SIGKILL)]


def test_kill_never_signals_a_reused_pid_or_its_own_process_group() -> None:
    table = FakeProcessTable(
        [_proc(100, 1, 777), _proc(101, 100, 777), _proc(OWN_PID, 1, OWN_PGID, TAG)]
    )
    _handler(table).handle(_request(_action(7, 100, OWN_PGID), term_wait_s=0.0))
    assert table.signals == []
    assert set(table.procs) == {100, 101, OWN_PID}


def test_kill_stray_takes_only_this_states_unknown_tags() -> None:
    table = FakeProcessTable(
        [
            _proc(300, 1, 300, "landing-lease-3-s42xold"),
            _proc(400, 1, 400, TAG),
            _proc(500, 1, 500, "landing-lease-3-s99xother"),
            _proc(600, 1, 600, "landing-lease-3-s42xdead", stat="Z"),
        ]
    )
    result = _handler(table).handle(
        _request(state_id="42", known_tags=frozenset({TAG}))
    )
    assert [(r.kind, r.pid, r.outcome) for r in result.rows] == [
        ("kill_stray", 300, "killed")
    ]
    assert set(table.procs) == {400, 500, 600}


def test_kill_stray_sweep_does_not_run_without_the_open_lease_tags() -> None:
    table = FakeProcessTable([_proc(300, 1, 300, "landing-lease-3-s42xold")])
    result = _handler(table).handle(_request(state_id="42"))
    assert result.rows == ()
    assert table.signals == []


def test_kill_on_another_host_is_refused_and_signals_nothing() -> None:
    table = FakeProcessTable([_proc(100, 1, 100, TAG)])
    request = ModelWorkerKillRequest(
        correlation_id=uuid4(),
        worker_host="another-host",
        kills=(_action(7, 100, 100),),
    )
    result = _handler(table).handle(request)
    assert result.rows[0].outcome == "error"
    assert result.refused.startswith("wrong-host")
    assert table.signals == []


def test_kill_ends_a_real_tagged_process_of_this_host() -> None:
    tag = f"landing-lease-1-s{os.getpid()}x{uuid4().hex}"
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env={**os.environ, "LANDING_WORKER_TAG": tag},
        start_new_session=True,
    )
    try:
        request = ModelWorkerKillRequest(
            correlation_id=uuid4(),
            worker_host=socket.gethostname(),
            kills=(_action(1, child.pid, child.pid, tag),),
        )
        result = HandlerPrLandingWorkerKill().handle(request)
        assert result.rows[0].outcome == "killed"
        assert child.wait(timeout=10) < 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_kill_run_on_the_local_runtime_publishes_the_completed_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[str] = []
    publish = EventBusInmemory.publish

    async def _record(
        bus: EventBusInmemory, topic: str, *args: object, **kwargs: object
    ) -> None:
        published.append(topic)
        await publish(bus, topic, *args, **kwargs)

    monkeypatch.setattr(EventBusInmemory, "publish", _record)
    # Another host's request: the whole chain runs and no process is signalled.
    request = tmp_path / "request.json"
    request.write_text(
        ModelWorkerKillRequest(
            correlation_id=uuid4(),
            worker_host=f"not-{socket.gethostname()}",
            kills=(_action(7, 100, 100),),
        ).model_dump_json(),
        encoding="utf-8",
    )
    runtime = RuntimeLocal(
        REPO / "src/omnimarket/nodes" / NODE / "contract.yaml",
        state_root=tmp_path / "state",
        input_path=request,
        timeout=30,
    )
    runtime.run()
    assert "onex.evt.omnimarket.pr-landing-worker-kill-completed.v1" in published


def _yaml(relative: str) -> dict[str, object]:
    data = yaml.safe_load((REPO / relative).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_kill_workflow_names_the_node_as_the_step_that_replaces_the_controller_step() -> (
    None
):
    workflow = _yaml(
        "src/omnimarket/contracts/landing_workflow/landing_workflow.v1.yaml"
    )
    steps = {s["id"]: s for s in workflow["steps"]}
    step = steps["worker_kill"]
    assert step["node"] == NODE
    assert "replaces" in step["role"]
    contract = _yaml(f"src/omnimarket/nodes/{NODE}/contract.yaml")
    assert step["command_topic"] in contract["event_bus"]["subscribe_topics"]
    assert contract["terminal_event"] in contract["event_bus"]["publish_topics"]


@pytest.mark.parametrize("kind", ["kill_worker", "kill_stray"])
def test_kill_inventory_row_reads_ported_with_the_node_name(kind: str) -> None:
    inventory = _yaml("docs/reference/landing_controller_act_inventory.yaml")
    row = next(r for r in inventory["rows"] if r["kind"] == kind)
    assert row["status"] == "ported"
    assert row["nodes"] == [NODE]
    assert (REPO / "src/omnimarket/nodes" / NODE).is_dir()
