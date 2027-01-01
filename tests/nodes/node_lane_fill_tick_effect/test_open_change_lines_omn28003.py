# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC10 (OMN-28003): an open red or conflicting pull request of ours with no live worker becomes a queue line by itself.

Every test runs ``main``, the CronJob's own entry, with the queue's store, the ledger read, the runner and the alarm
delivery replaced by fakes; the watcher state, the ticket snapshot and the clone are real files.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import _issue, _Lab

pytestmark = pytest.mark.unit

FILE = "src/omnimarket/handlers/named_thing.py"


def _git(clone: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(),
    ).stdout.strip()


def _write(clone: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        path = clone / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    _git(clone, "add", "-A")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    clone = tmp_path / "home" / "omnimarket"
    clone.mkdir(parents=True)
    _git(clone, "init", "-q")
    _write(clone, {FILE: "x = 1\n"})
    _git(clone, "commit", "-q", "-m", "start")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    return tmp_path / "home"


def _head(home: Path, ticket: str, value: int = 2) -> str:
    """A change's head commit: the edited file and the ticket's contract."""
    clone = home / "omnimarket"
    _git(clone, "checkout", "-q", "--detach", "refs/remotes/origin/dev")
    _write(
        clone,
        {
            FILE: f"x = {value}\n",
            f"contracts/{ticket}.yaml": "delivers: [AC1]\n",
        },
    )
    _git(clone, "commit", "-q", "-m", f"fix({ticket}): a change")
    return _git(clone, "rev-parse", "HEAD")


def _change(
    number: int,
    head: str,
    *,
    ticket: str,
    title: str = "a change",
    cls: str = "red",
    conclusion: str = "failure",
    merge_state: str = "BLOCKED",
    author: str = "op-login",
    draft: bool = False,
) -> tuple[str, dict[str, Any]]:
    facts = {
        "state": "OPEN",
        "draft": draft,
        "author": author,
        "author_is_bot": False,
        "repo": "omnimarket",
        "number": number,
        "base": "dev",
        "head_ref": f"branch-{number}",
        "head_sha": head,
        "title": f"fix({ticket}): {title}",
    }
    return f"omnimarket#{number}", {
        "cls": cls,
        "facts": facts,
        "ci": {"red_facts": [["Tests (Split 1/2)", conclusion, "1", "t"]]},
        "review": {"merge_state": merge_state},
    }


def _lab(
    tmp_path: Path,
    home: Path,
    issues: list[dict[str, Any]],
    changes: list[tuple[str, dict[str, Any]]],
    *,
    running: int = 30,
    claimed_tickets: tuple[str, ...] = (),
) -> _Lab:
    lab = _Lab(tmp_path, issues, running=running, claimed_tickets=claimed_tickets)
    watcher = tmp_path / "watcher.json"
    watcher.write_text(
        json.dumps({"operator": "op-login", "prs": dict(changes)}), encoding="utf-8"
    )
    lab.environ = {
        "OMNI_HOME": str(home),
        "ONEX_PR_WATCHER_STATE": str(watcher),
        "ONEX_UMBRELLA_TICKETS": "OMN-17427",
    }
    return lab


def _stored(lab: _Lab) -> list[str]:
    return [name for name in lab.lanes() if name.startswith("q-pr-")]


def test_a_red_change_with_no_worker_becomes_a_line_at_the_floor(
    tmp_path: Path, home: Path
) -> None:
    head = _head(home, "OMN-9001")
    change = _change(1, head, ticket="OMN-9001")
    lab = _lab(tmp_path, home, [_issue(9001)], [change])
    assert lab.run() == 0
    lane = f"q-pr-omnimarket-1-{head[:8]}"
    assert _stored(lab) == [lane], lab.kept()["floor"]
    line = lane_queue.parse_line(lab.queue.document(lane) or "")
    assert line.ticket == "OMN-9001"
    assert f"fix-site: omnimarket@dev:{FILE}" in line.brief
    assert "proves: AC1" in line.brief
    assert "continues-pr=omnimarket#1" in line.brief
    assert "Tests (Split 1/2)" in line.brief
    assert lab.kept()["floor"]["stored"] == [lane]


def test_a_conflicting_change_is_told_to_merge_its_base(
    tmp_path: Path, home: Path
) -> None:
    head = _head(home, "OMN-9001")
    change = _change(1, head, ticket="OMN-9001", cls="conflicted", merge_state="DIRTY")
    lab = _lab(tmp_path, home, [_issue(9001)], [change])
    assert lab.run() == 0
    line = lab.queue.document(f"q-pr-omnimarket-1-{head[:8]}") or ""
    assert "It conflicts with dev: merge dev into the branch" in line


def test_the_same_head_is_stored_once(tmp_path: Path, home: Path) -> None:
    head = _head(home, "OMN-9001")
    change = _change(1, head, ticket="OMN-9001")
    lab = _lab(tmp_path, home, [_issue(9001)], [change])
    assert lab.run() == 0
    assert lab.run() == 0
    assert len(_stored(lab)) == 1


def test_delegation_work_is_stored_first(tmp_path: Path, home: Path) -> None:
    first = _head(home, "OMN-9001", 2)
    second = _head(home, "OMN-9002", 3)
    changes = [
        _change(2, first, ticket="OMN-9001", title="a tidy up"),
        _change(1, second, ticket="OMN-9002", title="delegation route"),
    ]
    lab = _lab(tmp_path, home, [_issue(9001), _issue(9002)], changes)
    assert lab.run() == 0
    assert [name.split("-")[3] for name in _stored(lab)] == ["1", "2"]


@pytest.mark.parametrize(
    ("changed", "claimed"),
    [
        ({"draft": True}, ()),
        ({"cls": "held-excluded"}, ()),
        ({"cls": "pending"}, ()),
        ({"conclusion": "cancelled"}, ()),
        ({"author": "someone-else"}, ()),
        ({}, ("OMN-9001",)),
    ],
    ids=["draft", "held", "pending", "cancelled-only", "not-ours", "claimed"],
)
def test_a_change_that_needs_no_worker_gives_no_line(
    tmp_path: Path, home: Path, changed: dict[str, Any], claimed: tuple[str, ...]
) -> None:
    head = _head(home, "OMN-9001")
    change = _change(1, head, ticket="OMN-9001", **changed)
    lab = _lab(tmp_path, home, [_issue(9001)], [change], claimed_tickets=claimed)
    assert lab.run() == 0
    assert _stored(lab) == []


def test_a_collaborators_ticket_gives_no_line(tmp_path: Path, home: Path) -> None:
    head = _head(home, "OMN-9001")
    change = _change(1, head, ticket="OMN-9001")
    lab = _lab(tmp_path, home, [_issue(9001, assignee="another-id")], [change])
    assert lab.run() == 0
    assert _stored(lab) == []
    assert lab.kept()["floor"]["skipped"]["open-collaborator"] == 1


def test_a_change_on_a_main_repository_declares_its_site_at_main(
    tmp_path: Path, home: Path
) -> None:
    clone = home / "omnimarket"
    _git(clone, "update-ref", "refs/remotes/origin/main", "refs/remotes/origin/dev")
    head = _head(home, "OMN-9001")
    _git(clone, "update-ref", "-d", "refs/remotes/origin/dev")
    ref, record = _change(1, head, ticket="OMN-9001")
    record["facts"]["base"] = "main"
    lab = _lab(tmp_path, home, [_issue(9001)], [(ref, record)])
    assert lab.run() == 0
    line = lab.queue.document(f"q-pr-omnimarket-1-{head[:8]}") or ""
    assert f"fix-site: omnimarket@main:{FILE}" in line


def test_no_more_lines_wait_than_the_floor(tmp_path: Path, home: Path) -> None:
    heads = [_head(home, f"OMN-{9001 + i}", i + 2) for i in range(3)]
    changes = [
        _change(i + 1, head, ticket=f"OMN-{9001 + i}") for i, head in enumerate(heads)
    ]
    lab = _lab(tmp_path, home, [_issue(9001 + i) for i in range(3)], changes, running=2)
    lab.max_lanes = "2"
    assert lab.run(floor=2) == 0
    assert lab.run(floor=2) == 0
    assert len(_stored(lab)) == 2
