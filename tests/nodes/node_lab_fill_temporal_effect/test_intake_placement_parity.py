# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``queue-load`` stores and refuses what the placement check answers for the same brief (OMN-27841 AC9).

A line the check refuses is refused. A line it cannot judge is stored, and the load's answer names it and the fact it
missed. No trouble of the check stops a load.

``recorded_placement_checks.json`` holds, for each line, the request the queue sent, the exit code and the answer of the
installed program over the made-up git world built here. The program in these tests replays a recorded answer only for the
recorded request (folders, commit ids and clock times set aside), and exits 64 for any other.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_check import (
    HandlerPlacementCheck,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementCheckLine,
    ModelPlacementCheckRequest,
)

pytestmark = pytest.mark.unit

RECORDED = Path(__file__).with_name("recorded_placement_checks.json")
REPO = "widgets"
NODES = "src/widgets/nodes"
BASELINED = f"{NODES}/handler_big.py"
PROGRAM_NODE = "src/omni/nodes/node_dispatch_brief_shape_compute"


def _brief(ticket: str, work: str, site: str) -> str:
    return (
        f"Read at: {{read_at}}\n{work}\n"
        f"fix-site: {REPO}@dev:{NODES}/{site}\n"
        f"ticket-criteria: {ticket}\n> - [ ] AC1: the reader answers -- falsifier: a unit test\n"
        "proves: AC1"
    )


#: Each case: the line's lane, ticket and brief.
CASES: dict[str, tuple[str, str]] = {
    "baselined": (
        "OMN-101",
        _brief("OMN-101", f"Add 20 lines to `{BASELINED}`.", "handler_big.py"),
    ),
    "frozen": (
        "OMN-102",
        _brief("OMN-102", f"Add `{NODES}/handler_new.py`.", "handler_a.py"),
    ),
    "open-pr-on-site": (
        "OMN-103",
        _brief("OMN-103", "Repair the reader.", "handler_c.py"),
    ),
    "open-pr-on-ticket": (
        "OMN-104",
        _brief("OMN-104", "Repair the reader.", "handler_d.py"),
    ),
    "clean": ("OMN-105", _brief("OMN-105", "Repair the reader.", "handler_b.py")),
    "draft-holder-unread": (
        "OMN-106",
        _brief("OMN-106", "Repair the reader.", "handler_e.py"),
    ),
}


def _git(clone: Path, *args: str) -> str:
    identity = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", "-C", str(clone), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env({**os.environ, **identity}),
    ).stdout.strip()


def _write(clone: Path, path: str, text: str) -> None:
    (clone / path).parent.mkdir(parents=True, exist_ok=True)
    (clone / path).write_text(text)


def _world(root: Path) -> Path:
    """A clone of a made-up repository, and the PR watcher state of its open pull requests; answers the state file."""
    clone = root / REPO
    clone.mkdir(parents=True)
    _git(clone, "init", "-q", "-b", "dev")
    for name in ("big", "a", "b", "c", "d", "e"):
        _write(clone, f"{NODES}/handler_{name}.py", "x = 1\n")
    _write(
        clone,
        ".onex_ratchets/canonical_file_shape_baseline.txt",
        BASELINED + "\n",
    )
    _write(
        clone,
        ".github/workflows/freeze.yml",
        "run: freeze-gate --policy no-growth\n",
    )
    _git(clone, "add", "-A")
    _git(clone, "commit", "-q", "-m", "base")
    base = _git(clone, "rev-parse", "HEAD")
    _git(clone, "update-ref", "refs/remotes/origin/dev", base)
    now = datetime.now(UTC)
    updated = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    prs: dict[str, Any] = {}
    for number, title, changed, draft in (
        (7, "fix: another reader", f"{NODES}/handler_c.py", False),
        (8, "fix: OMN-104 reader", "docs/notes.md", False),
        (9, "fix: OMN-106 reader", "docs/draft.md", True),
    ):
        _git(clone, "checkout", "-q", "-b", f"side-{number}", base)
        _write(clone, changed, f"x = {number}\n")
        _git(clone, "add", "-A")
        _git(clone, "commit", "-q", "-m", f"side {number}")
        prs[f"{REPO}#{number}"] = {
            "queued": False,
            "facts": {
                "repo": REPO,
                "state": "OPEN",
                "author": "writer",
                "title": title,
                "body": "",
                "head_ref": f"side-{number}",
                "base": "dev",
                "head_sha": _git(clone, "rev-parse", "HEAD"),
                "draft": draft,
                "updated_at": updated,
            },
        }
    _git(clone, "checkout", "-q", "dev")
    state = root / "watcher-state.json"
    state.write_text(
        json.dumps(
            {
                "last_tick": now.isoformat(),
                "operator": "operator",
                "repos": {REPO: {"default_branch": "dev"}},
                "branches": {f"{REPO}@dev": {"sha": base}},
                "prs": prs,
            }
        )
    )
    return state


def _normalise(request: dict[str, Any]) -> dict[str, Any]:
    """The request without folders, commit ids and clock times; the replaying program runs this same source."""
    out = dict(request)
    for name in ("roots", "state_age_s", "as_of"):
        out.pop(name, None)
    if re.fullmatch("[0-9a-f]{40}", out.get("revision", "")):
        out["revision"] = "<commit>"
    out["brief"] = re.sub(r"(?m)^(queue-age:|Read at:).*$", r"\1", out.get("brief", ""))
    if out.get("pull_requests") is not None:
        out["pull_requests"] = [
            {k: v for k, v in pr.items() if k != "updated_at"}
            for pr in out["pull_requests"]
        ]
    return out


def _install(root: Path, body: str) -> Path:
    """A temporary install whose program is ``body``; answers the path the settings row names as the runner."""
    handlers = root / PROGRAM_NODE / "handlers"
    handlers.mkdir(parents=True)
    for folder in (handlers, *list(handlers.parents)[:3]):
        (folder / "__init__.py").write_text("")
    (handlers / "handler_dispatch_brief_shape.py").write_text(body)
    return root / "skills" / "remote-lane" / "runner.py"


def _replay_body(cases: list[dict[str, Any]]) -> str:
    return (
        "import json, re, sys\n"
        "from typing import Any\n"
        f"CASES = json.loads({json.dumps(json.dumps(cases))})\n"
        f"{inspect.getsource(_normalise)}\n"
        "got = _normalise(json.load(sys.stdin))\n"
        "for case in CASES:\n"
        "    if case['request'] == got:\n"
        "        print(json.dumps(case['answer']))\n"
        "        raise SystemExit(case['exit'])\n"
        "print('unrecorded request', json.dumps(got), file=sys.stderr)\n"
        "raise SystemExit(64)\n"
    )


def _recorded() -> dict[str, Any]:
    return dict(json.loads(RECORDED.read_text()))


def _line(name: str, read_at: str) -> str:
    ticket, brief = CASES[name]
    cell = brief.format(read_at=read_at).replace("\n", "\\n")
    return f"q-{name}\t{ticket}\t{REPO}\tlab\t-\t{cell}\tsonnet\n"


class _LimitStore:
    def __init__(self, document: dict[str, Any] | None) -> None:
        self.document = document
        self.silent = False

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("queue-load never writes the settings store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        assert overlay_id == "lane_queue_placement_check"
        if self.silent:
            raise TimeoutError("store silent")
        return None if self.document is None else {"document": self.document}


class _Door:
    """One queue, one world, one installed program and the settings store's time limit."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
    ) -> None:
        self.tmp_path = tmp_path
        self.registry = tmp_path / "registry"
        self.state = _world(self.registry)
        self.runner = _install(tmp_path / "install", body)
        self.rows: list[str] = []
        self.limits = _LimitStore({"time_limit_seconds": 60})
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: datetime.now(UTC),
            lease_ttl_seconds=600,
        )
        self.settings(str(self.runner))
        self.config = fill.load_queue_config(str(self.registry))
        self.config["runner_python"] = sys.executable
        self.env = {
            "ONEX_PR_WATCHER_STATE": str(self.state),
            "ONEX_UMBRELLA_TICKETS": "OMN-17427",
            "PATH": os.environ["PATH"],
        }
        monkeypatch.setattr(
            fill,
            "refusal_appender",
            lambda *_: lambda lane, *_rest: self.rows.append(lane),
        )

    def settings(self, runner: str) -> None:
        row = lane_queue.ModelLaneQueueSettings(
            max_running_lanes=1,
            runner=runner,
            place_flags=("--flag",),
            secret_folder="/none",
            secret_names=(),
        )
        self.queue.put_document(fill.SETTINGS_KEY, row.model_dump_json())

    def load(self, *names: str) -> tuple[dict[str, Any], tuple[Any, ...]]:
        read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return fill.load_text(
            self.config,
            self.queue,
            self.env,
            lambda: datetime.now(UTC),
            "".join(_line(name, read_at) for name in names),
            limits_store=self.limits,
        )

    def stored(self, name: str) -> bool:
        return self.queue.document(f"q-{name}") is not None


@pytest.fixture(autouse=True)
def _placement_clear() -> None:
    """Turns off the folder's clear stand-in: these tests run the real check."""


@pytest.fixture
def door(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Door:
    return _Door(tmp_path, monkeypatch, _replay_body(list(_recorded().values())))


def _reason(recorded: dict[str, Any]) -> str:
    answer = recorded["answer"]
    if recorded["exit"] == 2:
        return "; ".join(each["message"] for each in answer["refusals"])
    return "; ".join(
        f"placement-unknown {each['check']}: {each['missing']}"
        for each in answer["unknowns"]
    )


def _look(answer: dict[str, Any]) -> dict[str, Any]:
    return dict(answer["placement_look"])


def _unknown_reasons(answer: dict[str, Any]) -> dict[str, str]:
    return {each["lane"]: each["reason"] for each in _look(answer)["unknown"]}


@pytest.mark.parametrize("name", list(CASES))
def test_intake_placement_parity_stores_and_refuses_as_recorded(
    door: _Door, name: str
) -> None:
    recorded = _recorded()[name]
    answer, refused = door.load(name)
    assert _look(answer)["looked"] == 1
    if recorded["exit"] != 2:
        assert door.stored(name), "a line the check did not refuse is stored"
        assert (refused, door.rows) == ((), []), "only a refusal writes a row"
        expected = {f"q-{name}": _reason(recorded)} if recorded["exit"] == 3 else {}
        assert _unknown_reasons(answer) == expected, "an unknown line is named"
        assert "clear" not in json.dumps(_look(answer))
        return
    assert not door.stored(name), "a refused line is not stored"
    assert [each.reason for each in refused] == [_reason(recorded)]
    assert answer["refused_names"] == [f"q-{name}"]
    assert door.rows == [f"q-{name}"]
    assert _unknown_reasons(answer) == {}


def test_intake_placement_parity_record_covers_each_placement_rule() -> None:
    recorded = _recorded()
    assert {name: case["exit"] for name, case in recorded.items()} == {
        "baselined": 2,
        "frozen": 2,
        "open-pr-on-site": 2,
        "open-pr-on-ticket": 2,
        "clean": 0,
        "draft-holder-unread": 3,
    }


def test_intake_placement_parity_one_file_keeps_the_clear_line(door: _Door) -> None:
    answer, refused = door.load("baselined", "clean", "draft-holder-unread")
    assert answer["stored_names"] == ["q-clean", "q-draft-holder-unread"]
    assert [each.lane for each in refused] == ["q-baselined"]
    assert list(_unknown_reasons(answer)) == ["q-draft-holder-unread"]
    assert _look(answer)["looked"] == 3, "refused lines are in the count of looked"


def _run_load(
    door: _Door,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *names: str,
) -> tuple[int, Any]:
    queue_file = door.tmp_path / "lines.tsv"
    read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    queue_file.write_text("".join(_line(name, read_at) for name in names))
    real = fill.load_queue_config

    def config(root: str) -> dict[str, Any]:
        return {**real(root), "runner_python": sys.executable}

    monkeypatch.setattr(fill, "load_queue_config", config)
    parser = argparse.ArgumentParser()
    parser.set_defaults(verb="queue-load")
    fill.add_arguments(parser, "queue-load")
    args = parser.parse_args(
        ["--registry-root", str(door.registry), "--file", str(queue_file)]
    )
    store = InMemoryFloorStateStore()
    HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    ).put_document(fill.SETTINGS_KEY, door.queue.document(fill.SETTINGS_KEY) or "")
    code = fill.run_verb(args, store=store, environ=door.env, limits_store=door.limits)
    return code, capsys.readouterr()


def test_intake_placement_parity_verb_exits_65(
    door: _Door, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = _run_load(door, monkeypatch, capsys, "baselined")
    assert code == fill.EXIT_LINE_REFUSED
    assert _recorded()["baselined"]["answer"]["refusals"][0]["message"] in output.err


def _stored_unknown(door: _Door, fact: str) -> None:
    """The line is stored, named with the fact, and no row is written."""
    answer, refused = door.load("clean")
    assert door.stored("clean"), "a line the check could not judge is stored"
    assert (refused, door.rows) == ((), [])
    assert fact in _unknown_reasons(answer)["q-clean"]
    assert _unknown_reasons(answer)["q-clean"].startswith("placement-unknown ")
    assert sum(_look(answer)["unknown_by_missing"].values()) == 1


def test_intake_placement_parity_unbound_handler_answers_unknown() -> None:
    line = ModelPlacementCheckLine(
        lane="q-a", ticket="OMN-1", repo=REPO, pr="-", brief="x"
    )
    result = HandlerPlacementCheck().handle(ModelPlacementCheckRequest(lines=(line,)))
    assert result.refused == {}
    assert "no program is bound" in result.unknown["q-a"][0].missing


def test_intake_placement_parity_stores_with_no_settings_row(door: _Door) -> None:
    door.queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: datetime.now(UTC),
        lease_ttl_seconds=600,
    )
    _stored_unknown(door, "placement-settings")


def test_intake_placement_parity_stores_with_no_program_above_the_runner(
    door: _Door,
) -> None:
    door.settings(str(door.tmp_path / "elsewhere" / "runner.py"))
    _stored_unknown(door, "no program above the runner")


def test_intake_placement_parity_stores_when_the_program_cannot_start(
    door: _Door,
) -> None:
    door.config["runner_python"] = str(door.tmp_path / "no-python")
    _stored_unknown(door, "cannot start")


_CLEAR = json.dumps({"verdict": "clear", "refusals": [], "unknowns": []})


@pytest.mark.parametrize(
    ("body", "fact"),
    [
        ("raise SystemExit(64)\n", "exit 64"),
        ("import not_on_the_path\n", "exit 1"),
        (f"print({_CLEAR!r})\nraise SystemExit(1)\n", "exit 1"),
        ("print('not json')\n", "unreadable answer"),
        (f"print({_CLEAR!r})\nraise SystemExit(2)\n", "disagree"),
        (
            'print(\'{"verdict": "clear", "refusals": [{"check": "c", "message": "m"}], "unknowns": []}\')\n',
            "disagree",
        ),
        ("import time\ntime.sleep(30)\n", "time limit"),
    ],
)
def test_intake_placement_parity_stores_on_an_answer_that_is_not_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, fact: str
) -> None:
    door = _Door(tmp_path, monkeypatch, body)
    door.limits.document = {"time_limit_seconds": 2}
    _stored_unknown(door, fact)


def test_intake_placement_parity_one_timeout_stops_no_other_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = (
        "import json, sys, time\n"
        "if json.load(sys.stdin)['ticket'] == 'OMN-101':\n"
        "    time.sleep(30)\n"
        f"print({_CLEAR!r})\n"
    )
    door = _Door(tmp_path, monkeypatch, body)
    door.limits.document = {"time_limit_seconds": 3}
    answer, refused = door.load("baselined", "clean")
    assert (door.stored("baselined"), door.stored("clean"), refused) == (
        True,
        True,
        (),
    )
    assert list(_unknown_reasons(answer)) == ["q-baselined"], "one line's trouble"


def test_intake_placement_parity_stores_on_an_unreadable_watcher_state(
    door: _Door,
) -> None:
    door.state.write_text("not json")
    # The load's own intake also reads this state; only the check's answer is under test.
    door.env["ONEX_PR_WATCHER_STATE"] = str(door.state)
    _stored_unknown(door, "watcher state unreadable")


def test_intake_placement_parity_stores_on_one_odd_pull_request_record(
    door: _Door,
) -> None:
    state = json.loads(door.state.read_text())
    state["prs"][f"{REPO}#7"] = {"queued": False}
    door.state.write_text(json.dumps(state))
    _stored_unknown(door, "watcher state unreadable")


@pytest.mark.parametrize(
    ("document", "said"),
    [
        (None, "placement look off: no record"),
        ({"time_limit_seconds": 0}, "placement look off: "),
        ({"time_limit_seconds": -5}, "placement look off: "),
        ({}, "placement look off: "),
        ("silent", "placement look off: "),
    ],
)
def test_intake_placement_parity_look_is_off_without_a_readable_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: Any, said: str
) -> None:
    log = tmp_path / "asked.jsonl"
    door = _Door(tmp_path, monkeypatch, _logging_program(log, _CLEAR, 0))
    if document == "silent":
        door.limits.silent = True
    else:
        door.limits.document = document
    answer, refused = door.load("baselined", "clean")
    assert (door.stored("baselined"), door.stored("clean")) == (True, True)
    assert (refused, door.rows) == ((), [])
    assert not log.exists(), "no program runs without a stored limit"
    look = _look(answer)
    assert look["off"].startswith(said)
    assert (look["looked"], look["unknown"], look["unknown_by_missing"]) == (0, [], {})
    if document is not None:
        assert look["off"] != "placement look off: no record"


def test_intake_placement_parity_counts_each_unknown_line_by_missing_fact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unread = json.dumps(
        {
            "verdict": "unknown",
            "refusals": [],
            "unknowns": [{"check": "open-pr", "missing": "the holders of widgets#9"}],
        }
    )
    door = _Door(tmp_path, monkeypatch, _logging_program(tmp_path / "log", unread, 3))
    answer, _refused = door.load("clean", "draft-holder-unread")
    assert list(_unknown_reasons(answer)) == ["q-clean", "q-draft-holder-unread"]
    assert _look(answer)["unknown_by_missing"] == {"the holders of widgets#9": 2}
    assert _look(answer)["looked"] == 2
    assert _look(answer)["off"] == ""


def test_intake_placement_parity_verb_keeps_note_and_refusal_of_mixed_lines(
    door: _Door, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = _run_load(
        door, monkeypatch, capsys, "baselined", "draft-holder-unread"
    )
    assert code == fill.EXIT_LINE_REFUSED
    answer = json.loads(output.out.splitlines()[-1])
    assert list(_unknown_reasons(answer)) == ["q-draft-holder-unread"]
    assert answer["stored_names"] == ["q-draft-holder-unread"]
    assert _look(answer)["looked"] == 2
    assert _recorded()["baselined"]["answer"]["refusals"][0]["message"] in output.err


def test_intake_placement_parity_verb_exits_0_on_an_unknown_line(
    door: _Door, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = _run_load(door, monkeypatch, capsys, "draft-holder-unread")
    assert code == 0
    answer = json.loads(output.out.splitlines()[-1])
    assert list(_unknown_reasons(answer)) == ["q-draft-holder-unread"]


@pytest.mark.parametrize(
    ("site", "revisions"),
    [
        ("creates: widgets@release:a/b.py", ["release"]),
        ("fix-site: `widgets@release:a/b.py`", ["release"]),
        ("- fix-site: widgets@release:a/b.py (the reader)", ["release"]),
        ("```text\nfix-site: widgets@release:a/b.py\n```", ["<commit>"]),
    ],
)
def test_intake_placement_parity_judges_the_declared_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    site: str,
    revisions: list[str],
) -> None:
    log = tmp_path / "asked.jsonl"
    door = _Door(tmp_path, monkeypatch, _logging_program(log, _CLEAR, 0))
    brief = f"Repair the reader.\n{site}"
    handler = fill.create_handler_placement_check(
        argv=(sys.executable, "-B", "-m", door.config["placement_check"]["module"]),
        child_env={"PYTHONPATH": str(tmp_path / "install" / "src")},
        watcher_state=door.state,
        clone_root=door.registry,
        git_timeout_seconds=30,
        time_limit_seconds=30,
        umbrella=lambda _ticket: False,
        now=lambda: datetime.now(UTC),
    )
    handler.handle(
        ModelPlacementCheckRequest(
            lines=(
                ModelPlacementCheckLine(
                    lane="q-a", ticket="OMN-105", repo=REPO, pr="-", brief=brief
                ),
            )
        )
    )
    assert [
        "<commit>" if len(each["revision"]) == 40 else each["revision"]
        for each in _asked(log)
    ] == revisions


def test_intake_placement_parity_is_not_asked_of_a_changed_claimed_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "asked.jsonl"
    door = _Door(tmp_path, monkeypatch, _logging_program(log, _CLEAR, 0))
    door.load("clean")
    log.unlink()
    monkeypatch.setattr(fill, "_has_claimed", lambda *_a, **_k: True)
    monkeypatch.setattr(fill, "_row_claimed", lambda *_a, **_k: True)
    monkeypatch.setattr(fill, "ended_appender", lambda *_: lambda *_a: None)
    read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    changed = _line("clean", read_at).replace(
        "proves: AC1", "> - [ ] AC2: b -- falsifier: a unit test\\nproves: AC1, AC2"
    )
    answer, refused = fill.load_text(
        door.config,
        door.queue,
        door.env,
        lambda: datetime.now(UTC),
        changed,
        limits_store=door.limits,
    )
    assert not log.exists(), "dev's own needs-split refusal comes first"
    assert [each.reason.split(":")[0] for each in refused] == [fill.NEEDS_SPLIT]
    assert _look(answer)["looked"] == 0


@pytest.mark.parametrize("name", ["baselined", "draft-holder-unread"])
def test_intake_placement_parity_owed_path_settles_stored_and_refused_lines(
    door: _Door, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    ticket = CASES[name][0]
    read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = type(
        "Line",
        (),
        {
            "raw": _line(name, read_at).rstrip("\n"),
            "change": f"{REPO}#1",
            "lane": f"q-{name}",
            "missing": ("AC1",),
        },
    )()
    result = type("Result", (), {"lines": (line,), "nothing_owed": (), "unread": ()})()
    monkeypatch.setattr(fill, "merged_deliveries", lambda *_a, **_k: ())
    monkeypatch.setattr(fill, "_ticket_reader", lambda *_a, **_k: lambda _ticket: None)
    monkeypatch.setattr(fill, "owed_criteria_lines", lambda *_a, **_k: result)
    fill.queue_owed_criteria(
        door.config,
        door.queue,
        door.env,
        lambda: datetime.now(UTC),
        limits_store=door.limits,
    )
    assert ticket
    settled = door.queue.document(fill.OWED_PREFIX + f"{REPO}#1") is not None
    assert settled, "a stored line and a refused line both answer the merge"


def test_intake_placement_parity_umbrella_and_continued_pr_reach_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen.json"
    door = _Door(
        tmp_path,
        monkeypatch,
        "import json, sys\n"
        f"open({str(seen)!r}, 'w').write(sys.stdin.read())\n"
        "print(json.dumps({'verdict': 'clear', 'refusals': [], 'unknowns': []}))\n",
    )
    read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    brief = _brief("OMN-17427", "Repair the reader.", "handler_b.py")
    brief += "\nUmbrella evidence: a made-up row"
    cell = brief.format(read_at=read_at).replace("\n", "\\n")
    answer, _refused = fill.load_text(
        door.config,
        door.queue,
        door.env,
        lambda: datetime.now(UTC),
        f"q-u\tOMN-17427\t{REPO}\tlab\t{REPO}#7\t{cell}\topus\n",
        limits_store=door.limits,
    )
    assert seen.exists(), answer["refused"]
    request = json.loads(seen.read_text())
    assert request["ticket_is_umbrella"] is True
    assert f"\ncontinues-pr={REPO}#7" in request["brief"]
    assert request["claim_prs"] == [f"{REPO}#7"]
    assert request["revision"] == "dev"
    assert "holders" not in request["pull_requests"][0]
    assert request["pull_requests"][0]["files"] == [f"{NODES}/handler_c.py"]


def _logging_program(log: Path, answer: str, exit_code: int) -> str:
    """A program that appends the brief it was sent and answers ``answer``."""
    return (
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(json.load(sys.stdin)) + '\\n')\n"
        f"print({answer!r})\n"
        f"raise SystemExit({exit_code})\n"
    )


def _asked(log: Path) -> list[dict[str, Any]]:
    return [json.loads(each) for each in log.read_text().splitlines()]


def test_intake_placement_parity_is_not_asked_of_a_line_the_queue_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "asked.jsonl"
    door = _Door(tmp_path, monkeypatch, _logging_program(log, _CLEAR, 0))
    read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    no_read_at = _line("baselined", read_at).replace(f"Read at: {read_at}\\n", "")
    answer, refused = fill.load_text(
        door.config,
        door.queue,
        door.env,
        lambda: datetime.now(UTC),
        no_read_at + _line("clean", read_at),
        limits_store=door.limits,
    )
    assert [each["ticket"] for each in _asked(log)] == ["OMN-105"]
    assert answer["stored_names"] == ["q-clean"]
    assert [each.lane for each in refused] == ["q-baselined"]
    assert _look(answer)["looked"] == 1, "a line refused earlier is not looked at"


def test_intake_placement_parity_reads_the_brief_the_load_corrected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "asked.jsonl"
    door = _Door(tmp_path, monkeypatch, _logging_program(log, _CLEAR, 0))
    real = fill._with_head_delivers

    def corrected(*args: Any) -> Any:
        load = real(*args)
        return load._replace(
            text=load.text.replace("Repair the reader.", "Repair the corrected one.")
        )

    monkeypatch.setattr(fill, "_with_head_delivers", corrected)
    door.load("clean")
    assert "Repair the corrected one." in _asked(log)[0]["brief"]
    assert "Repair the corrected one." in (door.queue.document("q-clean") or "")
