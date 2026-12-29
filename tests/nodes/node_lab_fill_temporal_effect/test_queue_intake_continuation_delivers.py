# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A continuing line's job delivers what its pull request head's contract declares (OMN-26961 AC5)."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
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

pytestmark = pytest.mark.unit

PR = "omnimarket#7"
QUOTE = (
    "ticket-criteria: OMN-1",
    "> - [ ] AC2: the door refuses -- falsifier: pytest tests/a.py",
    "> - [ ] AC4: integrated: the lab shows it -- falsifier: read the receipt",
)


def _git(clone: Path, *argv: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-C",
            str(clone),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            *argv,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


# Stands for ``onex ticket read``: it answers ``ticket.txt``.
_TICKET_COMMAND = """\
import json, pathlib
body = (pathlib.Path(__file__).parent / "ticket.txt").read_text()
result = {"ticket_status": "Backlog", "description_body": body}
print(json.dumps({"payload": {"result": result}}))
"""
#: A readable ticket that shows no AC2, so the AC2 a line types is dropped from its list.
NO_AC2 = tuple(
    f"- [ ] AC{number}: seen -- falsifier: pytest tests/a.py" for number in (4, 9)
)


class _Door:
    """``queue-load`` over one store, one clone and one PR watcher snapshot."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.capsys = capsys
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )
        self.state = root / "watcher.json"
        self.clone = root / "omnimarket"
        self.clone.mkdir()
        _git(self.clone, "init", "-q")
        self._commit("README.md", "base\n")
        _git(self.clone, "update-ref", "refs/remotes/origin/dev", "HEAD")

    def ticket(self, *criteria: str) -> None:
        """The ticket reads as ``criteria``; a door never told one cannot read it."""
        (self.root / "ticket.txt").write_text("\n".join(criteria), encoding="utf-8")
        (self.root / "ticket_read.py").write_text(_TICKET_COMMAND, encoding="utf-8")

    def _commit(self, path: str, text: str) -> str:
        target = self.clone / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        _git(self.clone, "add", path)
        _git(self.clone, "commit", "-qm", path)
        return _git(self.clone, "rev-parse", "HEAD")

    def head(self, text: str, path: str = "contracts/OMN-1.yaml") -> None:
        """The pull request's head: one commit over the base that writes ``path``."""
        self.watch(self._commit(path, text))

    def watch(self, sha: str) -> None:
        facts = {"state": "OPEN", "repo": "omnimarket", "base": "dev", "head_sha": sha}
        self.state.write_text(json.dumps({"prs": {PR: {"facts": facts}}}))

    def load(
        self,
        *lines: str,
        environ: dict[str, str] | None = None,
        held: tuple[str, ...] = (),
    ) -> tuple[int, dict[str, Any]]:
        source = self.root / "queue.tsv"
        source.write_text("".join(lines), encoding="utf-8")
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for name in fill.VERBS:
            fill.add_arguments(sub.add_parser(name), name)
        argv = ["queue-load", "--file", str(source), "--registry-root", str(self.root)]
        argv += held
        env = (
            {"ONEX_PR_WATCHER_STATE": str(self.state)}
            if environ is None
            else dict(environ)
        )
        if (reader := self.root / "ticket_read.py").exists():
            env["ONEX_TICKET_READ_COMMAND"] = f"{sys.executable} {reader}"
        code = fill.run_verb(parser.parse_args(argv), store=self.store, environ=env)
        out = self.capsys.readouterr().out
        return code, json.loads(out) if out else {}

    def delivers(self, lane: str = "q-a") -> list[str]:
        return json.loads(self.queue.document(f"@delivers/{lane}") or "null")

    def brief(self, lane: str = "q-a") -> str:
        return (self.queue.document(lane) or "").split("\t")[5].replace("\\n", "\n")


@pytest.fixture
def door(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> _Door:
    return _Door(tmp_path, capsys)


def _line(*said: str, proves: str = "AC2", pr: str = PR) -> str:
    brief = "\\n".join(
        [
            "kind: code",
            "Read at: 2026-12-14T19:00:00Z",
            *QUOTE,
            f"proves: {proves}",
            *said,
        ]
    )
    return f"q-a\tOMN-1\tomnimarket\tlab\t{pr}\t{brief}\tsonnet\n"


def _proves(brief: str) -> list[str]:
    return re.findall(r"(?m)^proves: (.*)$", brief)


@pytest.mark.parametrize("said", [(), (f"continues-pr={PR}",)])
def test_the_head_list_replaces_the_line_s_proves(
    door: _Door, said: tuple[str, ...]
) -> None:
    door.ticket(*NO_AC2)
    door.head("delivers: [AC4, AC9]\n")
    code, answer = door.load(_line(*said))
    # AC4 is integrated: and AC9 is in no quote: the change already claims both, so neither refuses the line.
    assert code == 0, answer
    assert door.delivers() == ["AC4", "AC9"]
    assert _proves(door.brief()) == ["AC4, AC9"]
    assert answer["head_delivers"] == {"q-a": ["AC4", "AC9"]}
    assert "head_delivers_unread" not in answer
    # The plan step parses the stored line again, and the launch text carries the same list.
    stored = lane_queue.parse_line(door.queue.document("q-a") or "")
    assert _proves(lane_queue.task_text(stored)) == ["AC4, AC9"]


@pytest.mark.parametrize(
    ("make_head", "why"),
    [
        (lambda door: door.watch("0" * 40), "cannot be read"),
        (lambda _: None, "no head"),
        (
            lambda door: door.head("delivers: [AC4]\n", "docs/a.yaml"),
            "changes no contracts/OMN-1.yaml",
        ),
        (lambda door: door.head("title: t\n"), "no delivers list"),
        (lambda door: door.head("delivers: [\n"), "no delivers list"),
    ],
)
def test_an_unread_head_loads_the_line_as_today_and_says_so(
    door: _Door, make_head: Any, why: str
) -> None:
    make_head(door)
    code, answer = door.load(_line())
    assert code == 0, answer
    assert door.delivers() == ["AC2"]
    assert _proves(door.brief()) == ["AC2"]
    assert "head_delivers" not in answer
    (unread,) = answer["head_delivers_unread"]
    assert unread["lane"] == "q-a"
    assert why in unread["reason"]
    # The one-lane refusal still holds for a label no head claims.
    assert door.load(_line(proves="AC4"))[0] == fill.EXIT_LINE_REFUSED


def test_a_line_cannot_claim_the_head_exemption_itself(door: _Door) -> None:
    code, answer = door.load(_line("head-delivers: AC4", proves="AC4"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert "which one lane cannot show" in answer["refused"][0]["reason"]


@pytest.mark.parametrize(
    ("said", "pr"),
    [((), "-"), ((f"cites-pr={PR}",), PR), ((f"supersedes-pr={PR}",), PR)],
)
def test_a_line_that_continues_nothing_keeps_its_proves(
    door: _Door, said: tuple[str, ...], pr: str
) -> None:
    door.head("delivers: [AC4]\n")
    code, answer = door.load(_line(*said, pr=pr))
    assert code == 0, answer
    assert door.delivers() == ["AC2"]
    assert "head_delivers" not in answer
    assert "head_delivers_unread" not in answer


def test_a_claimed_job_keeps_its_list_when_the_head_moves(door: _Door) -> None:
    door.ticket(*NO_AC2)
    door.head("delivers: [AC4]\n")
    assert door.load(_line())[0] == 0
    assert door.queue.lease("q-a", "run-1")
    assert door.queue.complete("q-a", "run-1")
    # The claimed lane pushes a head with another list, and the same file is loaded again.
    door.head("delivers: [AC2, AC4]\n")
    code, answer = door.load(_line())
    assert code == 0, answer
    assert door.delivers() == ["AC4"]


def test_a_job_claimed_before_its_head_was_readable_keeps_its_list(
    door: _Door,
) -> None:
    assert door.load(_line())[0] == 0
    assert door.queue.lease("q-a", "run-1")
    assert door.queue.complete("q-a", "run-1")
    door.head("delivers: [AC4]\n")
    code, answer = door.load(_line())
    assert code == 0, answer
    assert door.delivers() == ["AC2"]
    assert "head_delivers" not in answer


APPENDS = (
    "First step: `onex ticket append-criteria OMN-1 --label AC6 --line-file f`",
    "appends-criterion: AC6",
)


@pytest.mark.parametrize(
    ("said", "appended"),
    [
        (APPENDS, ["AC6"]),
        ((*APPENDS, "appends-criterion: AC7, AC8"), ["AC6", "AC7", "AC8"]),
        # No verb named: the line loaded before the head was joined to it, and still does.
        (("appends-criterion: AC6",), ["AC6"]),
    ],
)
def test_delivers_union_or_refused_keeps_every_appended_label(
    door: _Door, said: tuple[str, ...], appended: list[str]
) -> None:
    door.ticket(*NO_AC2)
    door.head("delivers: [AC4]\n")
    code, answer = door.load(_line(*said))
    assert code == 0, answer
    want = ["AC4", *appended]
    assert door.delivers() == want
    assert _proves(door.brief()) == [", ".join(want)]
    assert answer["head_delivers"] == {"q-a": want}
    stored = lane_queue.parse_line(door.queue.document("q-a") or "")
    assert _proves(lane_queue.task_text(stored)) == [", ".join(want)]


def test_an_unread_ticket_keeps_the_typed_label_beside_the_head_s(door: _Door) -> None:
    door.head("delivers: [AC4]\n")
    code, answer = door.load(_line())
    assert code == 0, answer
    assert door.delivers() == ["AC2", "AC4"]
    assert "cannot be read" in answer["scope_unresolved"][0]["reason"]


def test_delivers_union_or_refused_appended_label_is_not_exempt(door: _Door) -> None:
    door.head("delivers: [AC4]\n")
    quoted = "> - [ ] AC9: integrated: seen on the lab -- falsifier: read it"
    line = _line(*APPENDS, "appends-criterion: AC9")
    code, answer = door.load(line.replace(QUOTE[-1], f"{QUOTE[-1]}\\n{quoted}"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert (
        "`proves:` names AC9, which one lane cannot show"
        in (answer["refused"][0]["reason"])
    )


def _patch(door: _Door, contract: str, path: str = "contracts/OMN-1.yaml") -> str:
    """A saved patch under the registry root that writes ``path``; returns its relative name."""
    base = _git(door.clone, "rev-parse", "HEAD")
    head = door._commit(path, contract)
    diff = _git(door.clone, "diff", base, head)
    _git(door.clone, "reset", "-q", "--hard", base)
    name = "saved/q-z-hook-preflight-blocked.patch"
    target = door.root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(diff + "\n", encoding="utf-8")
    return name


@pytest.mark.parametrize(
    ("contract", "cited"),
    [
        ("title: t\ndelivers: [AC5]\n", "{name}"),
        ('title: t\ndelivers:\n  - "AC5"\nticket: OMN-1\n', "$OMNI_HOME/{name}"),
        ("delivers: [AC5]\n", "{root}/{name}"),
        ("delivers: [AC2, AC5]\n", "patch={name}"),
    ],
)
def test_delivers_union_or_refused_saved_patch_that_differs(
    door: _Door, contract: str, cited: str
) -> None:
    name = _patch(door, contract)
    said = cited.format(name=name, root=door.root)
    code, answer = door.load(_line(f"Restore the saved patch {said} first.", pr="-"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    (refused,) = answer["refused"]
    assert refused["lane"] == "q-a"
    assert name in refused["reason"]
    assert "AC5" in refused["reason"]
    assert "AC2" in refused["reason"]
    assert door.queue.document("q-a") is None


@pytest.mark.parametrize(
    ("contract", "path", "said"),
    [
        (
            "delivers: [AC2]\n",
            "contracts/OMN-1.yaml",
            "Restore the saved patch {name}.",
        ),
        (
            "delivers: [AC5]\n",
            "contracts/OMN-2.yaml",
            "Restore the saved patch {name}.",
        ),
        ("title: t\n", "contracts/OMN-1.yaml", "Restore the saved patch {name}."),
        (
            "delivers: [AC5]\n",
            "contracts/OMN-1.yaml",
            "> Restore the saved patch {name}.",
        ),
        ("delivers: [AC5]\n", "contracts/OMN-1.yaml", "Evidence only: {name}"),
        ("delivers: [AC5]\n", "contracts/OMN-1.yaml", "Restore saved/gone.patch"),
    ],
)
def test_delivers_union_or_refused_loads_what_it_cannot_refuse(
    door: _Door, contract: str, path: str, said: str
) -> None:
    name = _patch(door, contract, path)
    code, answer = door.load(_line(said.format(name=name), pr="-"))
    assert code == 0, answer["refused"]
    assert door.delivers() == ["AC2"]


def _root_state(door: _Door) -> Path:
    """The watcher state under the registry root, where the contract places it."""
    path = door.root / ".claude_scratch" / "pr-watcher" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize("environ", [{}, {"ONEX_PR_WATCHER_STATE": " "}])
def test_head_delivers_watcher_state_falls_back_to_the_registry_root(
    door: _Door, environ: dict[str, str]
) -> None:
    door.ticket(*NO_AC2)
    door.state = _root_state(door)
    door.head("delivers: [AC4]\n")
    code, answer = door.load(_line(), environ=environ)
    assert code == 0, answer
    assert door.delivers() == ["AC4"]
    assert answer["head_delivers"] == {"q-a": ["AC4"]}
    assert "head_delivers_unread" not in answer


def test_head_delivers_watcher_state_variable_wins_over_the_registry_root(
    door: _Door,
) -> None:
    door.ticket(*NO_AC2)
    door.head("delivers: [AC4]\n")
    _root_state(door).write_text(json.dumps({"prs": {}}))
    code, answer = door.load(_line())
    assert code == 0, answer
    assert door.delivers() == ["AC4"]


def test_head_delivers_watcher_state_absent_prints_the_line_left_as_typed(
    door: _Door,
) -> None:
    door.head("delivers: [AC4]\n")
    code, answer = door.load(_line(), environ={})
    assert code == 0, answer
    assert door.delivers() == ["AC2"]
    (unread,) = answer["head_delivers_unread"]
    assert unread["lane"] == "q-a"
    assert "no head" in unread["reason"]


@pytest.mark.parametrize(
    ("readable", "why"), [(True, "claimed before any head"), (False, "no head")]
)
def test_head_delivers_watcher_state_prints_a_claimed_line_left_as_typed(
    door: _Door, readable: bool, why: str
) -> None:
    # Claimed on its typed list; the next load types another one, which the claimed job does not take.
    assert door.load(_line(), environ={})[0] == 0
    assert door.queue.lease("q-a", "run-1")
    assert door.queue.complete("q-a", "run-1")
    door.head("delivers: [AC4]\n")
    if not readable:
        door.state.write_text(json.dumps({"prs": {}}))
    code, answer = door.load(_line(proves="AC2, AC4" if not readable else "AC2"))
    assert "head_delivers" not in answer
    (unread,) = answer["head_delivers_unread"]
    assert unread["lane"] == "q-a"
    assert why in unread["reason"], (code, answer)
