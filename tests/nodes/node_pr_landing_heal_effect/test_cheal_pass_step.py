# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract heal's step of the landing pass (OMN-27684): which changes it may push to, what it re-reads before a
push, what it records and that nothing is pushed while the push switch is off."""

from __future__ import annotations

import fcntl
import io
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from pydantic import ValidationError

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_pr_landing_heal_effect.handlers import (
    handler_pr_landing_heal as runtime,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HOST_PROTOCOL,
    HandlerPrLandingHealPass,
    HandlerPrLandingHealTargets,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelPrLandingHealRequest,
    ModelPrLandingHealResult,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal_targets import (
    ModelHealChange,
    ModelHealPassAnswer,
    ModelHealPassRecord,
    ModelHealPassRequest,
    ModelHealPassSettings,
    ModelPrLandingHealTargetsRequest,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
NEW = "c" * 40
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
            "verdict": "GREEN",
            **over,
        }
    )


def _pick(*changes: ModelHealChange, **over: Any) -> Any:
    request: dict[str, Any] = {
        "changes": changes,
        "authors": ("ours",),
        "repositories": ("Alpha",),
        "lane_rows": (),
        "hold_rows": (),
        "claimed_prs": (),
        "leased": (),
        "never_lanes": ("rsd-takeover",),
        **over,
    }
    picker = HandlerPrLandingHealTargets()
    return picker.handle(ModelPrLandingHealTargetsRequest.model_validate(request))


def test_cheal_our_conflicted_green_change_is_a_target() -> None:
    picked = _pick(_change())
    assert picked.targets == {"alpha#1": HEAD}
    assert picked.head_refs == {"alpha#1": "topic"}
    assert picked.bases == {"alpha#1": "dev"}
    assert (picked.holds, picked.leased, picked.skipped) == ({}, (), {})


def test_cheal_our_draft_that_nobody_works_on_is_a_target() -> None:
    assert _pick(_change(draft=True)).targets == {"alpha#1": HEAD}


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"merge_state": "BEHIND"}, "not conflicting"),
        ({"subject": "beta#1"}, "repository out of scope"),
        ({"author": "colleague"}, "another author"),
        ({"queued": True}, "in a merge queue"),
        ({"red_checks": 1}, "not green"),
        ({"pending_checks": 1}, "not green"),
        ({"verdict": "NONE"}, "not green"),
        ({"verdict": ""}, "not green"),
        ({"checks_sha": "b" * 40}, "checks not read at this head"),
        ({"total_checks": 0}, "checks not read at this head"),
        ({"head_ref": ""}, "no branch read"),
        ({"base": ""}, "no branch read"),
    ],
)
def test_cheal_change_outside_the_rule_is_no_target(
    over: dict[str, Any], why: str
) -> None:
    picked = _pick(_change(**over))
    assert picked.targets == {}
    assert picked.skipped == {why: 1}


def _row(kind: str, lane: str, extra: str, at: str = AT) -> str:
    return f"{at} | {kind} | lane={lane} | {extra} | x"


@pytest.mark.parametrize("kind", ["CLAIM", "STATUS"])
@pytest.mark.parametrize(
    "extra", ["pr=alpha#1", "pr=example/Alpha#1", "pr=beta#2,alpha#1"]
)
def test_cheal_change_named_by_a_live_lane_is_held(kind: str, extra: str) -> None:
    picked = _pick(_change(), lane_rows=(_row(kind, "w", extra),))
    assert picked.holds == {"alpha#1": "a live lane names it"}


@pytest.mark.parametrize(
    "change",
    [_change(), _change(title="x", head_ref="omn-5-topic")],
    ids=["title", "branch"],
)
def test_cheal_change_whose_ticket_a_live_lane_holds_is_held(
    change: ModelHealChange,
) -> None:
    picked = _pick(change, lane_rows=(_row("CLAIM", "w", "ticket=OMN-5"),))
    assert picked.holds == {"alpha#1": "a live lane names its ticket"}


def test_cheal_terminal_releases_only_the_earlier_rows_of_its_lane() -> None:
    done = _row("TERMINAL", "w", "outcome=done", "2026-01-02T11:30:00Z")
    claim = _row("CLAIM", "w", "pr=alpha#1")
    assert _pick(_change(), lane_rows=(done, claim)).holds == {}
    later = _row("STATUS", "w", "pr=alpha#1", "2026-01-02T11:40:00Z")
    assert _pick(_change(), lane_rows=(done, claim, later)).holds != {}


def _hold(extra: str) -> str:
    return f"{AT} | HOLD | lane=w | id={AT}-w | {extra} | x"


@pytest.mark.parametrize(
    "extra",
    ["pr=alpha#1", "repo=example/alpha", "ticket=OMN-5", "to=all"],
    ids=["pr", "repository", "ticket-only", "names-nothing"],
)
def test_cheal_hold_in_force_holds_the_change(extra: str) -> None:
    picked = _pick(_change(), hold_rows=(_hold(extra),))
    assert picked.holds == {"alpha#1": "a ledger HOLD covers it"}


@pytest.mark.parametrize("release", ["", " | pr=alpha#1"])
def test_cheal_released_hold_holds_nothing(release: str) -> None:
    rows = (
        _hold("pr=alpha#1,alpha#2"),
        f"2026-01-02T11:30:00Z | RELEASE | lane=w | re={AT}-w{release} | x",
    )
    assert _pick(_change(), hold_rows=rows).holds == {}


@pytest.mark.parametrize(
    "extra",
    ["repo=alpha | surface=host-runtime", "ticket=OMN-5 | surface=host-runtime"],
)
def test_cheal_hold_of_a_lab_surface_holds_no_change(extra: str) -> None:
    assert _pick(_change(), hold_rows=(_hold(extra),)).holds == {}


def test_cheal_change_under_a_pr_claim_of_a_live_unit_is_held() -> None:
    picked = _pick(_change(), claimed_prs=("example/alpha#1",))
    assert picked.holds == {"alpha#1": "a live unit holds its PR claim"}


def test_cheal_change_under_a_worker_lease_is_leased() -> None:
    picked = _pick(_change(), leased=("example/Alpha#1",))
    assert (picked.leased, picked.holds) == (("alpha#1",), {})


@pytest.mark.parametrize(
    "row",
    [
        _row("CLAIM", "rsd-takeover-9", "pr=alpha#1"),
        _row("STATUS", "w", "parent=rsd-takeover-9 | ticket=OMN-5"),
        _row("TERMINAL", "rsd-takeover-9", "pr=alpha#1"),
    ],
    ids=["its-lane", "its-child", "ended"],
)
def test_cheal_change_of_an_excluded_session_is_never_a_target(row: str) -> None:
    picked = _pick(_change(), lane_rows=(row,))
    assert picked.targets == {}
    assert picked.skipped == {"another session's change": 1}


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


def _watcher(numbers: tuple[int, ...] = (1, 2), age: timedelta = timedelta()) -> str:
    prs: dict[str, Any] = {
        f"alpha#{n}": {
            "facts": {
                "state": "OPEN",
                "head_sha": HEAD,
                "head_ref": f"topic-{n}",
                "base": "dev",
                "author": "ours",
                "title": "x",
                "draft": True,
            },
            "ci": {
                "sha": HEAD,
                "red": [],
                "pending": [],
                "total": "2",
                "verdict": "GREEN",
            },
            "review": {"merge_state": "DIRTY"},
        }
        for n in numbers
    }
    prs["alpha#9"] = {"facts": {"state": "MERGED"}}
    return json.dumps({"last_tick": (datetime.now(UTC) - age).isoformat(), "prs": prs})


class _Host:
    """The host port: every input of one heal pass, and what the pass wrote."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.watcher = _watcher()
        self.leases = '{"leases": []}'
        self.claims: tuple[str, ...] = ()
        self.rows: tuple[str, ...] = ()
        self.failing = ""
        self.comments: list[tuple[str, str]] = []
        self.started: list[int] = []
        self.asked: list[tuple[str, int, tuple[str, ...]]] = []

    def _fail(self, name: str) -> None:
        if self.failing == name:
            raise RuntimeError(f"{name} unreadable")

    def priority(self) -> ModelLandingPriority:
        self._fail("priority")
        return _priority()

    def watcher_state(self) -> str:
        self._fail("watcher")
        return self.watcher

    def lease_state(self) -> str:
        self._fail("leases")
        return self.leases

    def claim_records(self) -> tuple[str, ...]:
        self._fail("claims")
        return self.claims

    def ledger_rows(
        self, *, reader: str, window_hours: int, kinds: tuple[str, ...]
    ) -> tuple[str, ...]:
        self._fail("ledger")
        self.asked.append((reader, window_hours, kinds))
        return tuple(r for r in self.rows if r.split("|")[1].strip() in kinds)

    def post_comment(self, subject: str, body: str) -> None:
        self._fail("comment")
        self.comments.append((subject, body))

    def state_directory(self, relative: str) -> Path:
        return self.root / relative

    def start_run(self, tick: int) -> None:
        self._fail("start")
        self.started.append(tick)


class _Runner:
    def __init__(self, outcome: str = "healed", fail: bool = False) -> None:
        self.requests: list[ModelPrLandingHealRequest] = []
        self._outcome, self._fail = outcome, fail

    def handle(self, request: ModelPrLandingHealRequest) -> ModelPrLandingHealResult:
        if self._fail:
            raise RuntimeError("runner broke")
        self.requests.append(request)
        return ModelPrLandingHealResult.model_validate(
            {
                "outcomes": [
                    {"subject": s, "head_sha": h, "outcome": self._outcome}
                    for s, h in request.targets.items()
                ],
                "state": {"memo": {"alpha#1": {"head": HEAD, "tick": request.tick}}},
            }
        )


def _pass(host: _Host, runner: _Runner) -> HandlerPrLandingHealPass:
    container = ModelONEXContainer()
    handler = HandlerPrLandingHealPass(container)
    runtime.register_pass_services(container, host=host, runner=runner)
    return handler


def _settings(push: bool) -> ModelHealPassSettings:
    return HandlerPrLandingHealPass.pass_settings().model_copy(update={"push": push})


def _run(
    handler: HandlerPrLandingHealPass, host: _Host, *, push: bool = True, tick: int = 7
) -> ModelHealPassRecord:
    record = handler.heal_run(host, _settings(push), tick=tick).record
    assert record is not None
    return record


def _records(host: _Host) -> list[dict[str, Any]]:
    directory = host.state_directory(_settings(False).state_directory)
    text = (directory / "records.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_cheal_the_contract_ships_with_the_push_switch_off() -> None:
    assert HandlerPrLandingHealPass.pass_settings().push is False
    assert HandlerPrLandingHealPass.pass_settings().never_lanes == ("rsd-takeover",)


def test_cheal_shadow_pass_pushes_nothing_and_writes_what_it_would_do(
    tmp_path: Path,
) -> None:
    host, runner = _Host(tmp_path), _Runner()
    host.rows = (_row("CLAIM", "w", "pr=alpha#1"),)
    record = _run(_pass(host, runner), host, push=False)
    assert runner.requests == []
    assert host.comments == []
    assert [row[:2] for row in record.rows] == [
        ("alpha#1", "held"),
        ("alpha#2", "shadow"),
    ]
    assert (record.status, record.targets, record.held) == ("shadow", 2, 1)
    directory = host.state_directory(_settings(False).state_directory)
    assert not (directory / "state.json").exists()
    assert _records(host)[-1]["status"] == "shadow"


def test_cheal_live_pass_hands_holds_and_leases_to_the_heal(tmp_path: Path) -> None:
    host, runner = _Host(tmp_path), _Runner()
    host.leases = json.dumps({"leases": [{"pr": "example/alpha#1", "lease_id": 3}]})
    host.claims = (
        json.dumps(
            {
                "pr_key": "example/alpha#2",
                "claimed_at": datetime.now(UTC).isoformat(),
                "last_heartbeat_at": datetime.now(UTC).isoformat(),
            }
        ),
    )
    record = _run(_pass(host, runner), host)
    (request,) = runner.requests
    assert request.leased == ("alpha#1",)
    assert request.holds == {"alpha#2": "a live unit holds its PR claim"}
    assert request.tick == 7
    assert (record.status, record.held) == ("ran", 2)
    directory = host.state_directory(_settings(True).state_directory)
    assert json.loads((directory / "state.json").read_text())["memo"]["alpha#1"]
    _run(_pass(host, runner), host, tick=9)
    assert runner.requests[-1].state.memo["alpha#1"].tick == 7


@pytest.mark.parametrize(("heartbeat_minutes", "live"), [(1, True), (90, False)])
def test_cheal_pr_claim_counts_while_heard_from_within_the_hold_window(
    tmp_path: Path, heartbeat_minutes: int, live: bool
) -> None:
    host, runner = _Host(tmp_path), _Runner()
    now = datetime.now(UTC)
    host.claims = (
        json.dumps(
            {
                "pr_key": "example/alpha#1",
                "claimed_at": (now - timedelta(hours=9)).isoformat(),
                "last_heartbeat_at": (
                    now - timedelta(minutes=heartbeat_minutes)
                ).isoformat(),
            }
        ),
    )
    _run(_pass(host, runner), host)
    assert ("alpha#1" in runner.requests[0].holds) is live


def test_cheal_ledger_is_read_over_the_settings_records_hold_window(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    _run(_pass(host, _Runner()), host)
    window = _priority().hold_window_hours
    assert host.asked == [
        ("landing-controller", window, ("CLAIM", "STATUS", "TERMINAL")),
        ("landing-controller", window, ("HOLD", "RELEASE")),
    ]


@pytest.mark.parametrize(
    "broken", ["priority", "watcher", "leases", "claims", "ledger"]
)
def test_cheal_an_unread_input_pushes_nothing(tmp_path: Path, broken: str) -> None:
    host, runner = _Host(tmp_path), _Runner()
    host.failing = broken
    record = _run(_pass(host, runner), host)
    assert record.status == "unread"
    assert broken in record.detail
    assert runner.requests == []
    assert _records(host)[-1]["status"] == "unread"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("watcher", ""),
        ("watcher", _watcher(age=timedelta(hours=1))),
        ("leases", "{}"),
        ("leases", "not json"),
        ("claims", ("not json",)),
    ],
    ids=["empty", "too-old", "no-lease-list", "torn-leases", "torn-claim"],
)
def test_cheal_a_bad_input_pushes_nothing(
    tmp_path: Path, field: str, value: Any
) -> None:
    host, runner = _Host(tmp_path), _Runner()
    setattr(host, field, value)
    assert _run(_pass(host, runner), host).status == "unread"
    assert runner.requests == []


@pytest.mark.parametrize("late", ["runner", "state"])
def test_cheal_an_error_after_the_reads_writes_its_record(
    tmp_path: Path, late: str
) -> None:
    host, runner = _Host(tmp_path), _Runner(fail=late == "runner")
    if late == "state":
        directory = host.state_directory(_settings(True).state_directory)
        directory.mkdir(parents=True)
        (directory / "state.json").write_text("torn", encoding="utf-8")
    record = _run(_pass(host, runner), host)
    assert record.status == "error"
    assert record.detail
    assert _records(host)[-1]["status"] == "error"


def test_cheal_no_run_starts_beside_one_that_holds_the_lock(tmp_path: Path) -> None:
    host, runner = _Host(tmp_path), _Runner()
    handler = _pass(host, runner)
    directory = host.state_directory(_settings(True).state_directory)
    directory.mkdir(parents=True)
    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert handler.heal_run(host, _settings(True), tick=1).status == "running"
        assert (
            handler.handle(ModelHealPassRequest(verb="heal-run", tick=1)).status
            == "running"
        )
        assert (
            handler.handle(ModelHealPassRequest(verb="heal-step", tick=1)).status
            == "running"
        )
    assert runner.requests == []
    assert host.started == []
    assert not (directory / "records.jsonl").exists()


def test_cheal_step_starts_a_run_and_answers_the_previous_record(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    handler = _pass(host, _Runner())
    first = handler.handle(ModelHealPassRequest(verb="heal-step", tick=1))
    assert (first.status, first.record, host.started) == ("started", None, [1])
    assert first.detail == ""
    _run(handler, host)
    again = handler.handle(ModelHealPassRequest(verb="heal-step", tick=2))
    assert again.record is not None
    assert again.record.status == "ran"
    assert host.started == [1, 2]
    directory = host.state_directory(_settings(True).state_directory)
    (directory / "records.jsonl").write_text("torn\n", encoding="utf-8")
    torn = handler.handle(ModelHealPassRequest(verb="heal-step", tick=3))
    assert (torn.status, torn.record) == ("started", None)
    assert "unreadable" in torn.detail


def test_cheal_step_that_cannot_start_a_run_says_so(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.failing = "start"
    answer = _pass(host, _Runner()).handle(
        ModelHealPassRequest(verb="heal-step", tick=1)
    )
    assert answer.status == "not_run"


def test_cheal_pass_without_a_host_runs_nothing() -> None:
    handler = HandlerPrLandingHealPass(ModelONEXContainer())
    answer = handler.handle(ModelHealPassRequest(verb="heal-run", tick=1))
    assert answer.status == "not_run"


def test_cheal_the_command_carries_no_environment() -> None:
    assert set(ModelHealPassRequest.model_fields) == {"verb", "tick"}
    with pytest.raises(ValidationError):
        ModelHealPassRequest.model_validate({"verb": "heal-run", "environ": {"A": "b"}})


def test_cheal_right_before_a_push_every_input_is_read_again(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    handler = _pass(host, _Runner())
    assert handler.before_push("alpha#1", HEAD) == ""
    host.rows = (_hold("pr=alpha#1"),)
    assert handler.before_push("alpha#1", HEAD) == "a ledger HOLD covers it"
    host.rows = ()
    host.leases = json.dumps({"leases": [{"pr": "alpha#1"}]})
    assert handler.before_push("alpha#1", HEAD) == "a landing worker holds its lease"
    host.leases = '{"leases": []}'
    assert "no longer a target" in handler.before_push("alpha#1", NEW)
    host.failing = "ledger"
    assert "not read again" in handler.before_push("alpha#1", HEAD)


def test_cheal_a_push_writes_the_old_and_new_head_on_the_change(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    handler = _pass(host, _Runner())
    assert handler.after_push("alpha#1", HEAD, NEW) == ""
    ((subject, body),) = host.comments
    assert subject == "alpha#1"
    assert HEAD in body
    assert NEW in body
    assert "short reading of the join" in body
    host.failing = "comment"
    assert "note was not posted" in handler.after_push("alpha#1", HEAD, NEW)


def _tick_env(tmp_path: Path, **over: str) -> dict[str, str]:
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
        **over,
    }


def test_cheal_command_line_step_starts_a_detached_run_that_records(
    tmp_path: Path,
) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", runtime.PASS_MODULE, "heal-step"],
        input=json.dumps({"step": "contract_heal", "tick": 3}),
        capture_output=True,
        text=True,
        env=_tick_env(tmp_path),
        timeout=120,
        check=True,
    )
    assert json.loads(proc.stdout.splitlines()[-1])["status"] == "started"
    directory = tmp_path / HandlerPrLandingHealPass.pass_settings().state_directory
    records = directory / "records.jsonl"
    deadline = time.monotonic() + 120
    while not (records.is_file() and records.read_text().endswith("\n")):
        assert time.monotonic() < deadline, "the detached run wrote no record"
        time.sleep(0.2)
    record = json.loads(records.read_text().splitlines()[-1])
    assert record["status"] == "unread"
    assert records.stat().st_mode & 0o077 == 0


def test_cheal_host_without_an_installed_controller_starts_nothing(
    tmp_path: Path,
) -> None:
    host = runtime.TickHostHealPass(
        {"HOME": str(tmp_path)}, HandlerPrLandingHealPass.pass_settings()
    )
    with pytest.raises((OSError, ValueError)):
        host.start_run(1)


def test_cheal_host_reads_the_files_of_the_tick_environment(tmp_path: Path) -> None:
    claims = tmp_path / "claims"
    claims.mkdir()
    (claims / "o--alpha--1.json").write_text('{"pr_key": "o/alpha#1"}')
    (claims / "dispatch:o--alpha.json").write_text("{}")
    landing = tmp_path / "landing"
    landing.mkdir()
    (landing / "state.json").write_text('{"leases": []}')
    (tmp_path / "watcher.json").write_text("W")
    environ = {
        "HOME": str(tmp_path),
        "ONEX_PR_CLAIMS_DIR": str(claims),
        "LANDING_STATE_DIR": str(landing),
        "ONEX_PR_WATCHER_STATE": str(tmp_path / "watcher.json"),
    }
    settings = HandlerPrLandingHealPass.pass_settings()
    host = runtime.TickHostHealPass(environ, settings)
    assert host.watcher_state() == "W"
    assert host.lease_state() == '{"leases": []}'
    assert host.claim_records() == ('{"pr_key": "o/alpha#1"}',)
    bare = runtime.TickHostHealPass({"HOME": str(tmp_path)}, settings)
    for read in (bare.watcher_state, bare.lease_state, bare.claim_records):
        with pytest.raises((OSError, ValueError)):
            read()


@pytest.mark.parametrize("code", [0, 1])
def test_cheal_host_comments_through_the_scm_write_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    sent: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> Any:
        sent.append(argv)
        assert kwargs["env"]["HOME"] == str(tmp_path)
        assert kwargs["timeout"] > 0
        return SimpleNamespace(returncode=code, stdout="", stderr="no answer")

    host = runtime.TickHostHealPass(
        {"HOME": str(tmp_path)}, HandlerPrLandingHealPass.pass_settings()
    )
    monkeypatch.setattr(host, "priority", _priority)
    monkeypatch.setattr(runtime.subprocess, "run", run)
    if code:
        with pytest.raises(RuntimeError, match="exited 1: no answer"):
            host.post_comment("alpha#12", "body")
    else:
        host.post_comment("alpha#12", "body")
    (argv,) = sent
    assert argv[3:8] == ["scm", "pr-comment", "OmniNode-ai/alpha#12", "--body", "body"]
    assert argv[8:12] == ["--bus-lane", "dev", "--lane", "landing-contract-heal"]


@pytest.mark.parametrize("root", ["", "registry"])
def test_cheal_wiring_gives_the_heal_the_steps_guard_and_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root: str
) -> None:
    built: list[tuple[Path, Any, Any]] = []

    async def heal_container(
        repos_root: Path, *, before_push: Any, after_push: Any
    ) -> ModelONEXContainer:
        built.append((repos_root, before_push, after_push))
        return ModelONEXContainer()

    monkeypatch.setattr(runtime, "heal_container", heal_container)
    container = ModelONEXContainer()
    step = HandlerPrLandingHealPass(container)
    runtime.wire_pass(
        container,
        {"HOME": str(tmp_path), "OMNI_HOME": root},
        before_push=step.before_push,
        after_push=step.after_push,
    )
    expected = [(Path(root), step.before_push, step.after_push)] if root else []
    assert built == expected
    assert isinstance(container.get_service(HOST_PROTOCOL), runtime.TickHostHealPass)


def test_cheal_shadow_pass_writes_a_leased_change_as_held(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.leases = json.dumps({"leases": [{"pr": "alpha#1"}]})
    record = _run(_pass(host, _Runner()), host, push=False)
    assert record.rows[0] == ("alpha#1", "held", "a landing worker holds its lease")


def test_cheal_a_heal_that_reports_a_failure_writes_an_error_record(
    tmp_path: Path,
) -> None:
    class Failed(_Runner):
        def handle(
            self, request: ModelPrLandingHealRequest
        ) -> ModelPrLandingHealResult:
            return (
                super()
                .handle(request)
                .model_copy(update={"terminal_failure_cause": "heal port unresolved"})
            )

    host = _Host(tmp_path)
    record = _run(_pass(host, Failed()), host)
    assert (record.status, record.detail) == ("error", "heal port unresolved")


def test_cheal_a_second_run_during_a_run_is_refused(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    seen: list[str] = []

    class Reentering(_Runner):
        def handle(
            self, request: ModelPrLandingHealRequest
        ) -> ModelPrLandingHealResult:
            other = _pass(host, _Runner())
            seen.append(other.heal_run(host, _settings(False), tick=8).status)
            return super().handle(request)

    _run(_pass(host, Reentering()), host)
    assert seen == ["running"]


@pytest.mark.parametrize(
    ("field", "value", "why"),
    [
        ("queued", {"position": 1}, "in a merge queue"),
        ("red", ["ci"], "not green"),
        ("pending", ["ci"], "not green"),
    ],
)
def test_cheal_watcher_state_of_a_change_reaches_the_pick(
    tmp_path: Path, field: str, value: Any, why: str
) -> None:
    host, runner = _Host(tmp_path), _Runner()
    state = json.loads(_watcher((1,)))
    record = state["prs"]["alpha#1"]
    (record if field == "queued" else record["ci"])[field] = value
    host.watcher = json.dumps(state)
    found = _run(_pass(host, runner), host)
    assert (found.targets, found.skipped) == (0, {why: 1})


def test_cheal_host_reads_pr_claims_under_the_declared_state_directory(
    tmp_path: Path,
) -> None:
    claims = tmp_path / "pr-queue" / "claims"
    claims.mkdir(parents=True)
    (claims / "o--alpha--2.json").write_text('{"pr_key": "o/alpha#2"}')
    host = runtime.TickHostHealPass(
        {"HOME": str(tmp_path), "ONEX_STATE_DIR": str(tmp_path)},
        HandlerPrLandingHealPass.pass_settings(),
    )
    assert host.claim_records() == ('{"pr_key": "o/alpha#2"}',)


def test_cheal_detached_run_takes_the_tick_commands_environment_over_the_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[dict[str, str]] = []
    command = tmp_path / "tick_command.json"
    command.write_text('{"env": {"OMNI_HOME": "from-command"}}', encoding="utf-8")
    host = runtime.TickHostHealPass(
        {
            "HOME": str(tmp_path),
            "OMNI_HOME": "from-step",
            "ONEX_LANDING_CONTROLLER_TICK_COMMAND": str(command),
        },
        HandlerPrLandingHealPass.pass_settings(),
    )
    monkeypatch.setattr(
        runtime.subprocess, "Popen", lambda _argv, **kw: started.append(kw["env"])
    )
    host.start_run(4)
    assert started[0]["OMNI_HOME"] == "from-command"


def test_cheal_step_command_takes_its_tick_from_the_step_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[ModelHealPassRequest] = []

    def handle(_self: HandlerPrLandingHealPass, request: ModelHealPassRequest) -> Any:
        seen.append(request)
        return ModelHealPassAnswer(status="started")

    monkeypatch.setattr(HandlerPrLandingHealPass, "handle", handle)
    monkeypatch.setattr(runtime, "wire_pass", lambda *_a, **_k: None)
    monkeypatch.setattr(runtime.sys, "stdin", io.StringIO('{"tick": 41}'))
    assert runtime.heal_pass_main(["heal-step"]) == 0
    assert seen == [ModelHealPassRequest(verb="heal-step", tick=41)]
