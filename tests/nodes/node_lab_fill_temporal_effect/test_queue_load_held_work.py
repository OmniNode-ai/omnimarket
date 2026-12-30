# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load refuses a new name for work the queue already holds (OMN-22678).

The names, the ticket, the change and the head are a recorded pair: a line refused by a full host stayed queued, a copy
of it under the old name plus one letter was stored too, and both ran.
"""

from __future__ import annotations

import argparse
import json
import os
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

FIRST = "q-rd9691-2250"
COPY = "q-rd9691-2250b"
TICKET = "OMN-28580"
PR = "omnimarket#9691"
HEAD = "21aee0c251fd2a630d67ef50d5b4a35bb4e851cf"
NEW_HEAD = "b84aa5a9b079e0637afaf3029da96a1b926386f5"


def _line(
    name: str,
    *,
    read_at: str = "2026-12-30T05:55:00Z",
    task: str = "Read the change as a second reader.",
    kind: str = "analysis",
    ticket: str = TICKET,
    pr: str = PR,
) -> str:
    brief = "\\n".join(
        [
            f"# Brief: {name} ({ticket})",
            f"Read at: {read_at}",
            f"kind: {kind}",
            f"cites-pr={PR}",
            task,
        ]
    )
    return "\t".join([name, ticket, "omnimarket", "-", pr, brief, "sonnet"])


def _copy(name: str = COPY, **said: Any) -> str:
    return _line(name, read_at="2026-12-30T07:16:00Z", **said)


class Lab:
    """One store, one watcher state and one ledger read command, all scratch."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.store = InMemoryFloorStateStore()
        self.rows = root / "ledger-rows.json"
        self.watcher = root / "watcher.json"
        self.rows.write_text("[]", encoding="utf-8")
        self.head(HEAD)
        reader = root / "ledger-read.py"
        reader.write_text(
            "import json, sys\n"
            "term = json.loads(sys.stdin.read())['term']\n"
            f"rows = json.loads(open({str(self.rows)!r}).read())\n"
            "print(json.dumps({'status': 'ok', 'truncated': False,"
            " 'lines': [r for r in rows if term in r]}))\n",
            encoding="utf-8",
        )
        self.environ = {
            "ONEX_LEDGER_BUS_READ_COMMAND": f"{sys.executable} {reader}",
            "ONEX_PR_WATCHER_STATE": str(self.watcher),
        }

    def head(self, sha: str) -> None:
        facts = {"head_sha": sha, "base": "dev", "state": "OPEN", "draft": False}
        self.watcher.write_text(
            json.dumps({"prs": {PR: {"facts": facts}}}), encoding="utf-8"
        )

    def end_row(self, lane: str, outcome: str, head: str = HEAD) -> str:
        at = (datetime.now(UTC) + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = (
            f"{at} | TERMINAL | lane={lane} | ticket={TICKET} | outcome={outcome}"
            f" | pr={PR} | head={head}"
        )
        self.rows.write_text(json.dumps([row]), encoding="utf-8")
        return row

    def end_rows(self, *cells: str) -> None:
        """End rows of ``FIRST``, one a second; the read answers them newest first."""
        start = datetime.now(UTC) + timedelta(seconds=2)
        rows = [
            f"{(start + timedelta(seconds=n)).strftime('%Y-%m-%dT%H:%M:%SZ')}"
            f" | TERMINAL | lane={FIRST} | ticket={TICKET} | {said}"
            for n, said in enumerate(cells)
        ]
        self.rows.write_text(json.dumps(rows[::-1]), encoding="utf-8")

    def commit(self, when: datetime) -> str:
        """The change's head becomes a commit of the scratch clone made at ``when``; its sha."""
        clone = self.root / PR.partition("#")[0]
        stamp = f"{int(when.timestamp())} +0000"
        dates = {
            "GIT_AUTHOR_DATE": stamp,
            "GIT_COMMITTER_DATE": stamp,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }

        def git(*args: str) -> str:
            done = subprocess.run(
                ["git", "-C", str(clone), *args],
                env=scrub_git_location_env(os.environ) | dates,
                capture_output=True,
                text=True,
                check=True,
            )
            return done.stdout.strip()

        if not clone.exists():
            clone.mkdir()
            git("init", "-q")
        git("commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", stamp)
        sha = git("rev-parse", "HEAD")
        self.head(sha)
        return sha

    def queue(self) -> HandlerFloorFillWorkQueue:
        return HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )

    def send(self, lane: str) -> None:
        queue = self.queue()
        assert queue.lease(lane, "placer")
        assert queue.complete(lane, "placer")

    def load(self, capsys: pytest.CaptureFixture[str], *lines: str) -> dict[str, str]:
        """Each refused line's reason by name."""
        source = self.root / "queue.tsv"
        source.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for verb in fill.VERBS:
            fill.add_arguments(sub.add_parser(verb), verb)
        argv = ["queue-load", "--file", str(source), "--registry-root", str(self.root)]
        capsys.readouterr()
        fill.run_verb(parser.parse_args(argv), store=self.store, environ=self.environ)
        said = capsys.readouterr().out.strip().splitlines()[-1]
        return {r["lane"]: r["reason"] for r in json.loads(said)["refused"]}


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_a_renamed_copy_of_a_waiting_line_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    refused = lab.load(capsys, _copy())
    assert f"held by line {FIRST} (waiting)" in refused[COPY]
    assert lab.queue().document(COPY) is None


def test_a_copy_in_the_same_load_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = lab.load(capsys, _line(FIRST), _copy())
    assert list(refused) == [COPY]
    assert FIRST in refused[COPY]


def test_a_copy_that_kept_the_old_name_in_its_brief_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    kept_name = _copy(FIRST).replace(f"{FIRST}\t", f"{COPY}\t", 1)
    assert COPY in lab.load(capsys, kept_name)


def test_a_renamed_copy_of_a_leased_line_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    assert lab.queue().lease(FIRST, "placer")
    assert f"held by line {FIRST} (leased)" in lab.load(capsys, _copy())[COPY]


def test_a_renamed_copy_of_a_running_line_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    assert f"held by line {FIRST} (running)" in lab.load(capsys, _copy())[COPY]


def test_a_copy_of_a_line_that_ended_done_on_this_head_names_the_end_row(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    row = lab.end_row(FIRST, "done")
    refused = lab.load(capsys, _copy())
    assert "ended done" in refused[COPY]
    assert row.split(" | ")[0] in refused[COPY]
    assert f"lane={FIRST}" in refused[COPY]


def test_a_second_reader_of_a_new_head_is_accepted(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    lab.end_row(FIRST, "done")
    lab.head(NEW_HEAD)
    assert lab.load(capsys, _copy()) == {}


def test_a_copy_of_a_line_that_ended_partial_is_accepted(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.load(capsys, _line(FIRST))
    lab.send(FIRST)
    lab.end_row(FIRST, "partial")
    assert lab.load(capsys, _copy()) == {}


@pytest.mark.parametrize(
    "said",
    [
        {"task": "Repair the red check."},
        {"kind": "analysis\\nLane kind: open-ended"},
        {"ticket": "OMN-28204"},
        {"pr": "omnimarket#9614"},
    ],
    ids=["other-task", "other-kind", "other-ticket", "other-change"],
)
def test_other_work_under_a_new_name_is_accepted(
    lab: Lab, capsys: pytest.CaptureFixture[str], said: dict[str, str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    assert lab.load(capsys, _copy(**said)) == {}


def test_the_same_name_loads_again(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    assert lab.load(capsys, _line(FIRST, read_at="2026-12-30T07:16:00Z")) == {}


DONE_WITH_HEAD = f"outcome=done | pr={PR} | head={HEAD}"
#: The row the runner writes after the lane's own one: the same end, no head.
RUNNER_DONE = "closes-CLAIM=2026-12-30T07:17:08Z | outcome=done | host=h000"


def _sent(lab: Lab, capsys: pytest.CaptureFixture[str], line: str = "") -> None:
    assert lab.load(capsys, line or _line(FIRST)) == {}
    lab.send(FIRST)


@pytest.mark.parametrize(
    "rows",
    [(DONE_WITH_HEAD, RUNNER_DONE), (RUNNER_DONE, DONE_WITH_HEAD)],
    ids=["head-on-the-older-row", "head-on-the-newer-row"],
)
def test_any_end_row_of_the_send_gives_the_head(
    lab: Lab, capsys: pytest.CaptureFixture[str], rows: tuple[str, str]
) -> None:
    _sent(lab, capsys)
    lab.end_rows(*rows)
    assert "ended done" in lab.load(capsys, _copy())[COPY]


@pytest.mark.parametrize(
    "rows",
    [
        (RUNNER_DONE,),
        ("outcome=done | head=", RUNNER_DONE),
        (DONE_WITH_HEAD, "outcome=partial"),
    ],
    ids=["no-row-names-a-head", "an-empty-head", "the-newest-outcome-is-not-done"],
)
def test_a_send_not_shown_done_on_this_head_is_loaded_again(
    lab: Lab, capsys: pytest.CaptureFixture[str], rows: tuple[str, ...]
) -> None:
    _sent(lab, capsys)
    lab.end_rows(*rows)
    assert lab.load(capsys, _copy()) == {}


def test_two_end_rows_with_two_heads_hold_either_head(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    _sent(lab, capsys)
    lab.end_rows(DONE_WITH_HEAD, f"outcome=done | head={NEW_HEAD}")
    assert COPY in lab.load(capsys, _copy())


def _later() -> datetime:
    return datetime.now(UTC) + timedelta(minutes=5)


@pytest.mark.parametrize("copy", [COPY, f"{FIRST}a"])
def test_a_letter_copy_of_a_running_line_is_loaded_when_the_head_moved(
    lab: Lab, capsys: pytest.CaptureFixture[str], copy: str
) -> None:
    _sent(lab, capsys)
    lab.commit(_later())
    assert lab.load(capsys, _copy(copy)) == {}


def test_two_letter_names_of_one_order_are_loaded_when_the_head_moved(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lab.load(capsys, _line(f"{FIRST}a")) == {}
    lab.send(f"{FIRST}a")
    lab.commit(_later())
    assert lab.load(capsys, _copy()) == {}


def test_a_letter_copy_of_a_running_line_on_the_same_head_is_refused(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.commit(datetime.now(UTC) - timedelta(minutes=5))
    _sent(lab, capsys)
    assert "(running)" in lab.load(capsys, _copy())[COPY]


@pytest.mark.parametrize(
    "copy",
    [
        f"{FIRST}-r2",
        f"{FIRST}bc",
        f"{FIRST}0b",
        "q-rd9691b-2250",
        "q-second-reader",
    ],
    ids=["round", "two-letters", "five-digits", "letter-elsewhere", "another-name"],
)
def test_another_new_name_of_a_running_line_is_refused_when_the_head_moved(
    lab: Lab, capsys: pytest.CaptureFixture[str], copy: str
) -> None:
    _sent(lab, capsys)
    lab.commit(_later())
    assert "(running)" in lab.load(capsys, _copy(copy))[copy]


@pytest.mark.parametrize("state", ["waiting", "leased"])
def test_a_letter_copy_of_a_line_not_yet_sent_is_refused_after_a_new_head(
    lab: Lab, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    assert lab.load(capsys, _line(FIRST)) == {}
    if state == "leased":
        assert lab.queue().lease(FIRST, "placer")
    lab.commit(_later())
    assert f"({state})" in lab.load(capsys, _copy())[COPY]


@pytest.mark.parametrize("clone", ["absent", "without-the-head"])
def test_a_head_the_clone_cannot_date_keeps_a_running_line_held(
    lab: Lab, capsys: pytest.CaptureFixture[str], clone: str
) -> None:
    _sent(lab, capsys)
    if clone == "without-the-head":
        lab.commit(_later())
    lab.head(NEW_HEAD)
    assert "(running)" in lab.load(capsys, _copy())[COPY]


@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired("git", 1), FileNotFoundError("git")],
    ids=["too-slow", "no-git"],
)
def test_a_git_error_keeps_a_running_line_held(
    lab: Lab,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    _sent(lab, capsys)
    lab.commit(_later())
    real = subprocess.run

    def run(args: list[str], **kwargs: Any) -> Any:
        if args[0] == "git" and "--format=%ct" in args:
            raise error
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert "(running)" in lab.load(capsys, _copy())[COPY]


@pytest.mark.parametrize(
    ("second_task", "refused"),
    [("Do part b.", False), ("Do part a.", True)],
    ids=["two-parts", "one-part-twice"],
)
def test_parts_of_one_job_are_two_orders(
    lab: Lab, capsys: pytest.CaptureFixture[str], second_task: str, refused: bool
) -> None:
    said = lab.load(
        capsys,
        _line(f"{FIRST}a", task="Do part a."),
        _line(f"{FIRST}b", task=second_task),
    )
    assert (f"{FIRST}b" in said) is refused


def test_a_done_line_with_no_change_holds_its_work_whatever_the_head(
    lab: Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    _sent(lab, capsys, _line(FIRST, pr="-"))
    lab.end_rows("outcome=done")
    assert "ended done" in lab.load(capsys, _copy(pr="-"))[COPY]


@pytest.mark.parametrize("state", ["done", "running"])
def test_an_unread_watcher_state_is_no_head(
    lab: Lab, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    """A done line is not shown done on the present head, so it loads; a running line stays held."""
    _sent(lab, capsys)
    lab.commit(_later())
    lab.watcher.unlink()
    if state == "done":
        lab.end_rows(DONE_WITH_HEAD)
    assert (COPY in lab.load(capsys, _copy())) is (state == "running")


def test_the_handler_reads_the_queue_states_the_queue_writes() -> None:
    from omnimarket.nodes.node_floor_fill_orchestrator.handlers import (
        handler_floor_fill_work_queue as queue,
    )
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
        handler_queue_ticket_refusals as refusals,
    )

    for name in ("END_MARK", "STATE_DONE", "STATE_LEASED", "STATE_REFUSED"):
        assert getattr(refusals, name) == getattr(queue, name), name
