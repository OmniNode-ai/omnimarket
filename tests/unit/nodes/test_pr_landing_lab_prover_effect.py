# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass starts the per-repository lab prover and reaps it (OMN-27689).

Built from the recorded controller ticks 16464 to 16763: ``lab_spawn spawned`` (ticks 16468, 16482) and
``lab_release recorded`` (ticks 16467, 16472). The rows in the fixture are built from the controller's
``lab_step`` code, one per kind and outcome. The node must return the same kind, subject, lease id, outcome
and detail the controller logged, with the lease written before the spawn and the state held by the caller.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_prover import (
    DetachedLabProverPort,
    HandlerPrLandingLabProver,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.models.model_landing_lab_prover import (
    ModelLandingLabProverRequest,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "landing_lab_prover"
    / "rows.json"
)
RECORDED = json.loads(FIXTURE.read_text(encoding="utf-8"))
NOW = RECORDED["now"]
HEAD = "a" * 40


class FakePort:
    def __init__(
        self, *, alive: bool = False, result: Any = None, pid: int | None = 4242
    ) -> None:
        self.alive = alive
        self.result = result
        self.pid = pid
        self.calls: list[str] = []
        self.saved: list[dict[str, Any]] = []

    def probe(self, lease_id: int) -> tuple[bool, bool]:
        self.calls.append("probe")
        return (self.alive, self.alive)

    def read_result(self, lease_id: int) -> Any:
        return self.result

    def kill(self, lease_id: int) -> dict[str, list[int]]:
        self.calls.append("kill")
        return {"termed": [1], "killed": []}

    def mark_released(self, lease_id: int, now: str) -> None:
        self.calls.append("release")

    def save_state(self, state: dict[str, Any]) -> None:
        self.calls.append("save")
        self.saved.append(json.loads(json.dumps(state)))

    def spawn(self, lease_id: int, repo: str, job: dict[str, Any]) -> int | None:
        self.calls.append("spawn")
        return self.pid


def _handler(port: FakePort) -> HandlerPrLandingLabProver:
    container: Any = SimpleNamespace(get_service=lambda _key: port)
    return HandlerPrLandingLabProver(container)


def _pr(short: str, **over: Any) -> dict[str, Any]:
    pr = {
        "pr": f"OmniNode-ai/{short}",
        "head_sha": HEAD,
        "state": "open",
        "runtime": True,
        "ci": "green",
        "merge_state": "clean",
        "suspensions": ["gate"],
        "collaborator": False,
        "created_at": "2026-12-14T00:00:00Z",
    }
    pr.update(over)
    return pr


def _state(**over: Any) -> dict[str, Any]:
    st: dict[str, Any] = {
        "leases": {},
        "fails": {},
        "passes": {},
        "backoff": {},
        "next_id": 1,
        "log": [],
    }
    st.update(over)
    return st


def _request(
    state: dict[str, Any], prs: list[dict[str, Any]], **over: Any
) -> ModelLandingLabProverRequest:
    return ModelLandingLabProverRequest.model_validate(
        {
            "state": state,
            "prs": prs,
            "now": NOW,
            "ledger_path": "ledger.md",
            "lab_repos": ["omnibase_infra", "omnimarket"],
            **over,
        }
    )


def _row(kind: str, outcome: str, repo: str) -> dict[str, Any]:
    return next(
        r
        for r in RECORDED["rows"]
        if r["kind"] == kind and r["outcome"] == outcome and r["subject"] == repo
    )


def _logged(out: Any) -> list[dict[str, Any]]:
    return [
        {k: o[k] for k in ("kind", "subject", "lease_id", "outcome", "detail")}
        for o in (x.model_dump() for x in out.outcomes)
    ]


def _expect(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row[k] for k in ("kind", "subject", "lease_id", "outcome", "detail")}


def test_lab_spawn_spawned_matches_the_recorded_row_with_the_lease_written_first() -> (
    None
):
    row = _row("lab_spawn", "spawned", "omnimarket")
    state = _state(next_id=8)
    prs = [
        _pr("omnimarket#7001"),
        _pr("omnimarket#7002", created_at="2026-12-14T01:00:00Z"),
    ]
    port = FakePort()
    out = _handler(port).handle(
        _request(state, prs, pending={"omnimarket#7100": "b" * 40})
    )
    assert _logged(out) == [_expect(row)]
    assert port.calls.index("save") < port.calls.index("spawn")
    assert port.saved[0]["leases"]["omnimarket"]["lease_id"] == 8
    assert out.next_state["leases"]["omnimarket"]["members"][0] == [
        "omnimarket#7001",
        HEAD,
    ]
    assert out.live == ["omnimarket"]


def test_lab_spawn_second_recorded_row_one_member_no_prefix() -> None:
    row = _row("lab_spawn", "spawned", "omnibase_infra")
    out = _handler(FakePort()).handle(
        _request(_state(next_id=4), [_pr("omnibase_infra#501")])
    )
    assert _logged(out) == [_expect(row)]


def test_lab_spawn_failed_when_the_process_has_no_pid() -> None:
    out = _handler(FakePort(pid=None)).handle(
        _request(_state(next_id=4), [_pr("omnibase_infra#501")])
    )
    assert out.outcomes[0].kind == "lab_spawn"
    assert out.outcomes[0].outcome == "spawn-failed"


@pytest.mark.parametrize(
    "case",
    [
        "queued",
        "pending_pass",
        "recorded_fail",
        "other_suspension",
        "skipped_repo",
        "red",
    ],
)
def test_lab_spawn_leaves_a_pr_the_gate_alone_does_not_hold(case: str) -> None:
    pr = _pr("omnimarket#7001")
    state = _state()
    over: dict[str, Any] = {}
    if case == "queued":
        over["queued"] = ["omnimarket#7001"]
    elif case == "pending_pass":
        over["pending"] = {"omnimarket#7001": HEAD}
    elif case == "recorded_fail":
        state["fails"] = {f"omnimarket#7001@{HEAD}": {"at": NOW, "note": ""}}
    elif case == "other_suspension":
        pr["suspensions"] = ["gate", "hold"]
    elif case == "skipped_repo":
        over["skip_repos"] = ["OmniNode-ai/omnimarket"]
    else:
        pr["ci"] = "red"
    out = _handler(FakePort()).handle(_request(state, [pr], **over))
    assert out.outcomes == []


def _lease(repo: str, lid: int, members: list[list[str]]) -> dict[str, Any]:
    return {
        "lease_id": lid,
        "repo": repo,
        "members": members,
        "pending": [],
        "spawned_at": "2026-12-14T03:00:00Z",
        "deadline_at": "2026-12-14T05:00:00Z",
    }


def test_lab_release_recorded_pass_matches_the_recorded_row_and_keeps_the_pass() -> (
    None
):
    row = _row("lab_release", "recorded", "omnimarket")
    members = [["omnimarket#7001", HEAD], ["omnimarket#7002", HEAD]]
    state = _state(leases={"omnimarket": _lease("omnimarket", 7, members)}, next_id=8)
    res = {
        "schema": "landing-lab-result/1",
        "verdicts": {
            "omnimarket#7001": {"verdict": "PASS", "head": HEAD},
            "omnimarket#7002": {"verdict": "PASS", "head": HEAD},
        },
        "runs": [],
    }
    port = FakePort(alive=False, result=res)
    out = _handler(port).handle(_request(state, []))
    assert _logged(out) == [_expect(row)]
    assert "omnimarket" not in out.next_state["leases"]
    assert f"omnimarket#7001@{HEAD}" in out.next_state["passes"]
    assert "release" in port.calls


def test_lab_release_recorded_fail_keeps_a_fail_verdict_with_a_ttl_entry() -> None:
    row = _row("lab_release", "recorded", "omnibase_infra")
    state = _state(
        leases={
            "omnibase_infra": _lease(
                "omnibase_infra", 3, [["omnibase_infra#501", HEAD]]
            )
        },
        next_id=4,
    )
    res = {
        "schema": "landing-lab-result/1",
        "verdicts": {
            "omnibase_infra#501": {"verdict": "FAIL", "head": HEAD, "note": "x"}
        },
    }
    out = _handler(FakePort(result=res)).handle(_request(state, []))
    assert _logged(out) == [_expect(row)]
    assert f"omnibase_infra#501@{HEAD}" in out.next_state["fails"]


def test_lab_release_no_result_backs_every_member_off() -> None:
    state = _state(
        leases={"omnimarket": _lease("omnimarket", 7, [["omnimarket#7001", HEAD]])},
        next_id=8,
    )
    out = _handler(FakePort(result=None)).handle(_request(state, []))
    assert out.outcomes[0].outcome == "no-result"
    assert f"omnimarket#7001@{HEAD}" in out.next_state["backoff"]


def test_a_live_prover_past_its_deadline_and_grace_is_killed_and_kept_live() -> None:
    state = _state(
        leases={"omnimarket": _lease("omnimarket", 7, [["omnimarket#7001", HEAD]])},
        next_id=8,
    )
    port = FakePort(alive=True)
    out = _handler(port).handle(_request(state, [], now="2026-12-14T06:00:00Z"))
    assert [(o.kind, o.outcome) for o in out.outcomes] == [("lab_kill", "killed")]
    assert out.live == ["omnimarket"]
    assert "omnimarket" in out.next_state["leases"]


# The adapter the landing pass registers: one detached prover process per lease (OMN-27838).


def _port(
    tmp_path: Path, body: str = "", *, wait: float = 1.0
) -> DetachedLabProverPort:
    program = tmp_path / "prover.py"
    program.write_text(body)
    return DetachedLabProverPort(
        tmp_path / "lab", [sys.executable, str(program)], kill_wait_seconds=wait
    )


def _write_lease(tmp_path: Path, text: str) -> None:
    directory = tmp_path / "lab" / "workers" / "000001"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "lease.json").write_text(text)


def _until(done: Any) -> None:
    deadline = time.monotonic() + 30
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0.05)


SLEEPS = "import time\ntime.sleep(60)\n"
# Says it is up only once SIGTERM is ignored, so the test never signals it before that.
IGNORES_TERM = """
import pathlib, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path("up").write_text("")
time.sleep(60)
"""


def test_the_adapter_refuses_a_state_that_is_no_object(tmp_path: Path) -> None:
    port = _port(tmp_path)
    assert port.load_state() == {}
    port.save_state({"fails": {}})
    assert port.load_state() == {"fails": {}}
    (tmp_path / "lab" / "state.json").write_text("[]")
    with pytest.raises(ValueError, match="not an object"):
        port.load_state()


@pytest.mark.parametrize("text", [None, "{", "{}", '{"pid": null}'])
def test_a_lease_with_no_readable_process_is_not_alive(
    tmp_path: Path, text: str | None
) -> None:
    port = _port(tmp_path)
    if text is not None:
        _write_lease(tmp_path, text)
    assert port.probe(1) == (False, False)
    assert port.read_result(1) is None
    assert port.kill(1) == {"termed": [], "killed": []}


def test_a_prover_runs_in_its_own_session_and_is_stopped(tmp_path: Path) -> None:
    port = _port(tmp_path, SLEEPS)
    pid = port.spawn(1, "omnimarket", {"candidates": []})
    assert pid is not None
    try:
        assert os.getsid(pid) == pid
        assert port.probe(1) == (True, True)
        assert port.kill(1) == {"termed": [pid], "killed": []}
        assert port.probe(1) == (False, False)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def test_a_prover_that_ignores_the_stop_is_killed(tmp_path: Path) -> None:
    port = _port(tmp_path, IGNORES_TERM, wait=0.2)
    pid = port.spawn(1, "omnimarket", {})
    assert pid is not None
    try:
        _until((tmp_path / "lab" / "workers" / "000001" / "up").exists)
        assert port.kill(1) == {"termed": [pid], "killed": [pid]}
        _until(lambda: port.probe(1) == (False, False))
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def test_an_ended_prover_is_collected_and_not_alive(tmp_path: Path) -> None:
    port = _port(tmp_path, "")
    assert port.spawn(1, "omnimarket", {}) is not None
    _until(lambda: port.probe(1) == (False, False))
    (tmp_path / "lab" / "workers" / "000001" / "result.json").write_text("{")
    assert port.read_result(1) is None
    port.mark_released(1, "2026-12-29T07:00:00Z")
    released = tmp_path / "lab" / "workers" / "000001" / "released.json"
    assert json.loads(released.read_text()) == {"at": "2026-12-29T07:00:00Z"}


def test_a_reused_process_id_is_not_the_prover(tmp_path: Path) -> None:
    other = subprocess.Popen([sys.executable, "-c", SLEEPS], start_new_session=True)
    try:
        _write_lease(tmp_path, json.dumps({"pid": other.pid}))
        assert _port(tmp_path).probe(1) == (False, False)
    finally:
        other.kill()
        other.wait()


def test_a_group_of_another_user_is_not_the_prover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = _port(tmp_path, SLEEPS)
    pid = port.spawn(1, "omnimarket", {})
    assert pid is not None

    def refused(_pid: int, _signal: int) -> None:
        raise PermissionError

    try:
        with monkeypatch.context() as patched:
            patched.setattr(os, "killpg", refused)
            assert port.probe(1) == (False, False)
    finally:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)


def test_a_prover_program_that_cannot_start_gives_no_process(tmp_path: Path) -> None:
    port = DetachedLabProverPort(
        tmp_path / "lab", [str(tmp_path / "absent")], kill_wait_seconds=0
    )
    assert port.spawn(1, "omnimarket", {}) is None
