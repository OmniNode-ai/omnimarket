# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract heal's step of the landing pass (OMN-27684): which changes it may push to, and one repair at a time."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_pr_landing_heal_effect.handlers import (
    handler_pr_landing_heal_pass as heal_pass,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal_targets import (
    HandlerPrLandingHealTargets,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal_targets import (
    ModelHealChange,
    ModelHealPassRecord,
    ModelPrLandingHealTargetsRequest,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

pytestmark = pytest.mark.unit

HEAL = heal_pass.HandlerPrLandingHealPass

HEAD = "a" * 40
NOW = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
AT = "2026-01-02T11:00:00Z"


def _change(subject: str = "alpha#1", **over: Any) -> ModelHealChange:
    return ModelHealChange.model_validate(
        {
            "subject": subject,
            "head_sha": HEAD,
            "head_ref": "topic",
            "base": "dev",
            "author": "ours",
            "title": "feat(OMN-5): x",
            "draft": False,
            "merge_state": "DIRTY",
            "checks_sha": HEAD,
            "total_checks": 3,
            **over,
        }
    )


def _pick(
    *changes: ModelHealChange,
    claims: tuple[str, ...] = (),
    holds: tuple[str, ...] = (),
) -> Any:
    return HandlerPrLandingHealTargets().handle(
        ModelPrLandingHealTargetsRequest(
            changes=changes,
            authors=("ours",),
            repositories=("Alpha",),
            claim_rows=claims,
            hold_rows=holds,
        )
    )


def test_our_conflicted_green_change_is_a_target() -> None:
    picked = _pick(_change())
    assert picked.targets == {"alpha#1": HEAD}
    assert picked.head_refs == {"alpha#1": "topic"}
    assert picked.bases == {"alpha#1": "dev"}
    assert (picked.holds, picked.skipped) == ({}, {})


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"merge_state": "BEHIND"}, "not conflicting"),
        ({"subject": "beta#1"}, "repository out of scope"),
        ({"author": "colleague"}, "another author"),
        ({"draft": True}, "draft"),
        ({"queued": True}, "in a merge queue"),
        ({"red_checks": 1}, "red"),
        ({"checks_sha": "b" * 40}, "checks not read at this head"),
        ({"total_checks": 0}, "checks not read at this head"),
        ({"head_ref": ""}, "no branch read"),
        ({"base": ""}, "no branch read"),
    ],
)
def test_change_that_is_not_ours_to_heal_is_no_target(
    over: dict[str, Any], why: str
) -> None:
    picked = _pick(_change(**over))
    assert picked.targets == {}
    assert picked.skipped == {why: 1}


def _claim(lane: str, extra: str, at: str = AT) -> str:
    return f"{at} | CLAIM | lane={lane} | {extra} | x"


@pytest.mark.parametrize(
    "extra", ["pr=alpha#1", "pr=example/Alpha#1", "pr=beta#2,alpha#1"]
)
def test_open_claim_on_the_change_holds_it(extra: str) -> None:
    picked = _pick(_change(), claims=(_claim("w", extra),))
    assert picked.holds == {"alpha#1": "a lane has an open claim on it"}


def test_open_claim_on_the_title_ticket_holds_it() -> None:
    picked = _pick(_change(), claims=(_claim("w", "ticket=OMN-5"),))
    assert picked.holds == {"alpha#1": "a lane has an open claim on its ticket"}


def test_terminal_after_the_claim_releases_it() -> None:
    done = "2026-01-02T11:30:00Z | TERMINAL | lane=w | outcome=done | x"
    assert _pick(_change(), claims=(done, _claim("w", "pr=alpha#1"))).holds == {}
    later = _claim("w", "pr=alpha#1", "2026-01-02T11:40:00Z")
    assert _pick(_change(), claims=(done, later)).holds != {}


def _hold(extra: str) -> str:
    return f"{AT} | HOLD | lane=w | id={AT}-w | {extra} | x"


@pytest.mark.parametrize("extra", ["pr=alpha#1", "repo=example/alpha"])
def test_hold_in_force_holds_it(extra: str) -> None:
    picked = _pick(_change(), holds=(_hold(extra),))
    assert picked.holds == {"alpha#1": "a ledger HOLD names it"}


@pytest.mark.parametrize("release", ["", " | pr=alpha#1"])
def test_released_hold_holds_nothing(release: str) -> None:
    rows = (
        _hold("pr=alpha#1,alpha#2"),
        f"2026-01-02T11:30:00Z | RELEASE | lane=w | re={AT}-w{release} | x",
    )
    assert _pick(_change(), holds=rows).holds == {}


def test_hold_of_a_lab_surface_is_not_a_repository_hold() -> None:
    picked = _pick(_change(), holds=(_hold("repo=alpha | surface=host-runtime"),))
    assert picked.holds == {}


class _Ledger:
    def __init__(self, rows: tuple[str, ...] = (), fail: bool = False) -> None:
        self.asked: list[tuple[str, int, tuple[str, ...]]] = []
        self._rows, self._fail = rows, fail

    def rows(
        self,
        *,
        reader: str,
        window_hours: int,
        kinds: Sequence[str] = (),
        lanes: Sequence[str] = (),
        ticket: str = "",
        term: str = "",
    ) -> tuple[str, ...]:
        if self._fail:
            raise LedgerReadError("unreadable")
        self.asked.append((reader, window_hours, tuple(kinds)))
        return tuple(r for r in self._rows if r.split("|")[1].strip() in kinds)

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        raise NotImplementedError


class _Port:
    def __init__(self, clock: list[float], outcome: str = "healed") -> None:
        self.calls: list[str] = []
        self._clock, self._outcome = clock, outcome

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]:
        self.calls.append(subject)
        self._clock[0] += 3600.0
        return self._outcome, "done"


class _Container:
    def __init__(self, port: _Port) -> None:
        self._port = port

    def get_service(self, _protocol: type) -> _Port:
        return self._port


def _priority() -> ModelLandingPriority:
    return ModelLandingPriority.model_validate(
        {
            "act": False,
            "authors": ["ours"],
            "classes": [{"name": "rest", "tickets": [], "opens_ready": True}],
            "repositories": {
                "alpha": {"ready": 1, "drafts_per_pass": 1, "returns_per_pass": 1}
            },
            "label": "waiting",
            "near_end_pending": 0,
            "state_max_age_seconds": 900,
            "ticket_max_age_seconds": 1,
            "ticket_max_depth": 1,
            "hold_window_hours": 1,
            "bus_lane": "dev",
            "bus_timeout_seconds": 1,
        }
    )


def _watcher(path: Path, numbers: tuple[int, ...], at: datetime = NOW) -> Path:
    prs: dict[str, Any] = {
        f"alpha#{n}": {
            "facts": {
                "state": "OPEN",
                "head_sha": HEAD,
                "head_ref": f"topic-{n}",
                "base": "dev",
                "author": "ours",
                "title": "x",
                "draft": False,
            },
            "ci": {"sha": HEAD, "red": [], "total": 2},
            "review": {"merge_state": "DIRTY"},
        }
        for n in numbers
    }
    prs["alpha#9"] = {"facts": {"state": "MERGED"}}
    path.write_text(
        json.dumps({"last_tick": at.isoformat(), "prs": prs}), encoding="utf-8"
    )
    return path


def _once(
    tmp_path: Path, port: _Port, clock: list[float], **over: Any
) -> ModelHealPassRecord:
    def handler() -> HandlerPrLandingHeal:
        built = HandlerPrLandingHeal(cast(ModelONEXContainer, _Container(port)))
        built.clock = lambda: clock[0]
        return built

    args: dict[str, Any] = {
        "watcher_path": _watcher(tmp_path / "watcher.json", (1, 2)),
        "priority": _priority,
        "ledger": _Ledger(),
        "handler": handler,
        "state_file": tmp_path / "state" / "state.json",
        "now": NOW,
        "tick": 100,
    }
    args.update(over)
    return HEAL.heal_once(HEAL.pass_settings(), **args)


def test_one_repair_that_outlasts_the_budget_defers_the_rest(tmp_path: Path) -> None:
    clock = [0.0]
    port = _Port(clock)
    record = _once(tmp_path, port, clock)
    assert port.calls == ["alpha#1"]
    assert [row[:2] for row in record.rows] == [
        ("alpha#1", "healed"),
        ("alpha#2", "deferred"),
    ]
    assert (record.status, record.targets, record.held) == ("ran", 2, 0)


def test_refused_change_backs_off_in_the_next_run(tmp_path: Path) -> None:
    clock = [0.0]
    port = _Port(clock, "refused")
    _once(tmp_path, port, clock)
    later = NOW + timedelta(minutes=5)
    _once(
        tmp_path,
        port,
        clock,
        now=later,
        tick=101,
        watcher_path=_watcher(tmp_path / "w2.json", (1, 2), later),
    )
    assert port.calls == ["alpha#1", "alpha#2"]


def test_the_ledger_is_read_for_claims_and_holds_and_a_claim_is_honoured(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    port = _Port(clock)
    ledger = _Ledger((_claim("w", "pr=alpha#1"),))
    record = _once(tmp_path, port, clock, ledger=ledger)
    assert (port.calls, record.held) == (["alpha#2"], 1)
    assert ledger.asked == [
        ("landing-controller", 1, ("CLAIM", "TERMINAL")),
        ("landing-controller", 1, ("HOLD", "RELEASE")),
    ]


@pytest.mark.parametrize("broken", ["ledger", "watcher", "priority"])
def test_an_unread_input_pushes_nothing(tmp_path: Path, broken: str) -> None:
    clock = [0.0]
    port = _Port(clock)

    def no_record() -> ModelLandingPriority:
        raise RuntimeError("no record")

    over: dict[str, Any] = {
        "ledger": {"ledger": _Ledger(fail=True)},
        "watcher": {
            "watcher_path": _watcher(
                tmp_path / "old.json", (1,), NOW - timedelta(hours=1)
            )
        },
        "priority": {"priority": no_record},
    }[broken]
    record = _once(tmp_path, port, clock, **over)
    assert record.status == "unread"
    assert record.detail
    assert port.calls == []


def test_the_watcher_fields_that_keep_a_change_out_are_read(tmp_path: Path) -> None:
    path = _watcher(tmp_path / "w.json", (1,))
    state = json.loads(path.read_text(encoding="utf-8"))
    record = state["prs"]["alpha#1"]
    record["queued"] = True
    record["facts"].update(draft=True, author="colleague", title="t")
    record["ci"] = {"sha": "b" * 40, "red": ["ci", "lint"], "total": 5}
    path.write_text(json.dumps(state), encoding="utf-8")
    (change,) = HEAL.watcher_changes(path, now=NOW, max_age_s=60)
    assert change == _change(
        head_ref="topic-1",
        author="colleague",
        title="t",
        draft=True,
        queued=True,
        checks_sha="b" * 40,
        red_checks=2,
        total_checks=5,
    )


def test_a_run_reads_this_hosts_watcher_and_heals_under_its_registry_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    port = _Port(clock)
    roots: list[Path] = []

    async def container(root: Path) -> _Container:
        roots.append(root)
        return _Container(port)

    watcher = _watcher(tmp_path / "w.json", (1,), datetime.now(UTC))
    monkeypatch.setenv("ONEX_PR_WATCHER_STATE", str(watcher))
    monkeypatch.setattr(HEAL, "store_priority", lambda _env: _priority())
    monkeypatch.setattr(heal_pass, "SubprocessLedgerRowsReader", lambda _env: _Ledger())
    monkeypatch.setattr(heal_pass, "heal_container", container)
    env = {"HOME": str(tmp_path), "OMNI_HOME": str(tmp_path / "root")}
    record = HEAL.heal_run(env, tick=7)
    assert (record.status, port.calls, roots) == (
        "ran",
        ["alpha#1"],
        [tmp_path / "root"],
    )
    state = tmp_path / HEAL.pass_settings().state_directory
    assert json.loads((state / "records.jsonl").read_text())["status"] == "ran"
    assert (state / "state.json").is_file()
    port._outcome = "refused"
    HEAL.heal_run(env, tick=9)
    memo = json.loads((state / "state.json").read_text())["memo"]
    assert memo["alpha#1"]["tick"] == 9


def _tick_env(tmp_path: Path) -> dict[str, str]:
    command = tmp_path / "tick_command.json"
    command.write_text(
        json.dumps(
            {"argv": ["true"], "env": {"OMNI_HOME": "", "ONEX_PR_WATCHER_STATE": ""}}
        ),
        encoding="utf-8",
    )
    return {
        **os.environ,
        # nothing of this host: the command's own empty values must win over these
        "OMNI_HOME": str(tmp_path / "no-root"),
        "ONEX_PR_WATCHER_STATE": str(tmp_path / "no-watcher.json"),
        "HOME": str(tmp_path),
        "ONEX_LANDING_CONTROLLER_TICK_COMMAND": str(command),
    }


def test_step_starts_a_detached_run_that_records(tmp_path: Path) -> None:
    env = _tick_env(tmp_path)
    first = HEAL.heal_step(env, tick=1)
    assert (first.status, first.record) == ("started", None)
    records = tmp_path / HEAL.pass_settings().state_directory / "records.jsonl"
    deadline = time.monotonic() + 120
    while not (records.is_file() and records.read_text().endswith("\n")):
        assert time.monotonic() < deadline, "the detached run wrote no record"
        time.sleep(0.2)
    record = json.loads(records.read_text().splitlines()[-1])
    assert record["status"] == "unread"
    assert record["detail"] == "no PR watcher state or registry root is declared"


def test_the_command_line_runs_the_step_with_the_passes_tick(tmp_path: Path) -> None:
    env = _tick_env(tmp_path)
    proc = subprocess.run(
        [sys.executable, "-m", heal_pass.MODULE, "heal-step"],
        input=json.dumps({"step": "contract_heal", "tick": 3}),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=True,
    )
    assert json.loads(proc.stdout.splitlines()[-1])["status"] == "started"


def test_step_starts_nothing_while_a_run_holds_the_lock(tmp_path: Path) -> None:
    env = _tick_env(tmp_path)
    state = tmp_path / HEAL.pass_settings().state_directory
    state.mkdir(parents=True)
    with (state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert HEAL.heal_step(env, tick=1).status == "running"
    assert not (state / "records.jsonl").exists()


def test_the_run_keeps_the_lock_until_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "pid"
    (tmp_path / "sleeping_run.py").write_text(
        "import os, time\n"
        f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(heal_pass, "MODULE", "sleeping_run")
    env = {**_tick_env(tmp_path), "PYTHONPATH": str(tmp_path)}
    assert HEAL.heal_step(env, tick=1).status == "started"
    try:
        assert HEAL.heal_step(env, tick=1).status == "running"
    finally:
        deadline = time.monotonic() + 30
        while not (pidfile.is_file() and pidfile.read_text()):
            assert time.monotonic() < deadline, "the run never started"
            time.sleep(0.1)
        pid = int(pidfile.read_text())
        assert os.getsid(pid) == pid, "the run must not share the step's session"
        os.kill(pid, signal.SIGKILL)


def test_step_without_an_installed_controller_runs_nothing(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path)}
    assert HEAL.heal_step(env, tick=1).status == "not_run"
    assert not (tmp_path / HEAL.pass_settings().state_directory).exists()
