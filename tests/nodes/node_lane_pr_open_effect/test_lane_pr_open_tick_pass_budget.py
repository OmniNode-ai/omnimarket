# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pr-open tick pass records what it spent and ends inside its unit limit (OMN-28069).

Both tests drive ``main`` as the unit does, with only the ledger read, the ledger append and
``subprocess.run`` (every ``onex scm`` call) replaced. The scm replacement advances a fake
monotonic clock and honours the ``timeout`` it is given, the way a real call would.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lane_pr_open_effect import runtime_lane_pr_open_tick as tick

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
NODES = Path(tick.__file__).resolve().parents[1]
HOST_ENV = {
    "ONEX_LEDGER_HOST_NAME": "somehost",
    "ONEX_LEDGER_BUS_APPEND_COMMAND": "x",
}


def unit_limit_s() -> float:
    contract = yaml.safe_load(
        (NODES / "node_host_installer_registry_units" / "contract.yaml").read_text()
    )
    return float(contract["units"]["lane-pr-open"]["schedule"]["run_timeout_s"])


class FakeHost:
    """The host the tick runs on: a clock, ``onex scm``, the ledger read and the append."""

    def __init__(self, requests: int, call_s: float) -> None:
        self.call_s = call_s
        self.now = 0.0
        self.opened: list[str] = []
        self.appended: list[str] = []
        self.calls: list[str] = []
        self.hanging_branches: set[str] = set()
        self.rows = [
            f"2026-12-16T17:{index:02d}:00Z | TERMINAL | lane=lane-{index} | ticket=OMN-27000 | "
            f"outcome=needs-pr-open | repo={REPO} | branch=omn-{index}-b | done"
            for index in range(requests)
        ]

    def monotonic(self) -> float:
        return self.now

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        verb = argv[argv.index("scm") + 1]
        self.calls.append(verb)
        branch = argv[argv.index("--branch") + 1] if "--branch" in argv else ""
        if "--head" in argv:
            branch = argv[argv.index("--head") + 1]
        cost = 10_000.0 if branch in self.hanging_branches else self.call_s
        timeout = float(kwargs["timeout"])
        if cost > timeout:
            self.now += timeout
            raise subprocess.TimeoutExpired(argv, timeout)
        self.now += cost
        if verb == "pr-create":
            self.opened.append(branch)
        out = json.dumps({"result": {"prs": []}})
        return subprocess.CompletedProcess(argv, 0, stdout=out + "\n", stderr="")

    def read_rows(self, _reader: str, _hours: int, **_: object) -> tuple[str, ...]:
        return (*self.rows, *self.appended)

    def append(self, row: str, **_: object) -> tuple[bool, str]:
        self.appended.append(row)
        return True, ""


def install(host: FakeHost, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    monkeypatch.setattr(tick, "read_ledger_rows_via_node", host.read_rows)
    monkeypatch.setattr(tick, "append_row_via_bus", host.append)
    monkeypatch.setattr("subprocess.run", host.run)
    monkeypatch.setattr("time.monotonic", host.monotonic)


def receipt(state_dir: Path) -> dict[str, Any]:
    loaded = json.loads((state_dir / "last-run.json").read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_receipt_records_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = FakeHost(requests=2, call_s=3.0)
    install(host, monkeypatch)

    assert tick.main(["--state-dir", str(tmp_path)]) == 0

    record = receipt(tmp_path)
    assert record["requests_handled"] == 2
    assert [call["verb"] for call in record["scm_calls"]] == host.calls
    assert {"pr-list", "pr-heads", "pr-create"} <= set(host.calls)
    assert all(call["wall_s"] == 3.0 for call in record["scm_calls"])
    assert all(call["repo"] == REPO for call in record["scm_calls"])


def test_pass_budget_leaves_the_rest_for_the_next_pass_and_retires_the_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 49 s is one pr-heads call measured on the lab host at load average 53.
    host = FakeHost(requests=8, call_s=49.0)
    install(host, monkeypatch)

    passes = 0
    while len(host.appended) < len(host.rows):
        started, answered = host.now, len(host.appended)
        assert tick.main(["--state-dir", str(tmp_path)]) == 0
        passes += 1
        assert host.now - started < unit_limit_s()
        assert len(host.appended) > answered, "a pass must answer something"
        record = receipt(tmp_path)
        assert record["requests_handled"] == len(host.appended) - answered
        assert record["requests_deferred"] == len(host.rows) - len(host.appended)
        assert passes <= len(host.rows)

    assert passes > 1
    # Each request answered is retired: every branch is opened exactly once, in order.
    assert host.opened == [f"omn-{index}-b" for index in range(8)]


def test_pass_budget_a_hanging_call_is_cut_and_does_not_hold_the_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost(requests=3, call_s=2.0)
    host.hanging_branches = {"omn-0-b"}
    install(host, monkeypatch)

    assert tick.main(["--state-dir", str(tmp_path)]) == 0

    assert host.now < unit_limit_s()
    assert host.opened == ["omn-1-b", "omn-2-b"]
    record = receipt(tmp_path)
    assert record["requests_handled"] == 2
    assert record["requests_deferred"] == 1
    assert "timeout" in {call["outcome"] for call in record["scm_calls"]}


def test_pass_budget_a_many_branch_request_finishes_over_several_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost(requests=0, call_s=49.0)
    host.rows = [
        "2026-12-16T17:00:00Z | TERMINAL | lane=lane-a | ticket=OMN-27000 | outcome=needs-pr-open | "
        f"repo={REPO} | branch=b1,b2,b3,b4,b5 | done"
    ]
    install(host, monkeypatch)

    for _ in range(6):
        started = host.now
        assert tick.main(["--state-dir", str(tmp_path)]) == 0
        assert host.now - started < unit_limit_s()
        if host.appended:
            break

    assert len(host.appended) == 1
    assert host.opened == ["b1", "b2", "b3", "b4", "b5"]
