# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The duplicate check asks git a fixed number of times, however many pull requests are open (OMN-19998).

Recorded on 2026-12-26 with 195 open pull requests: 1,194 ``merge-base`` and 1,368 ``rev-parse`` processes for one
check. On a busy host whose clone held 468 packs that took about 400 seconds, and five ``pr-create`` calls were cut
by their callers before the command was sent. The checkouts here are real; the one ``git diff`` for each open pull
request is the only read that may grow with their number.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from omnimarket.handlers.scm import scm_cli
from omnimarket.models.model_pr_duplicate_guard import ModelPrDuplicateGuardRequest
from omnimarket.nodes.node_pr_duplicate_snapshot_effect.handlers import (
    handler_pr_duplicate_snapshot as snapshot_module,
)
from omnimarket.protocols.protocol_ledger_rows_reader import ProtocolLedgerRowsReader
from tests.helpers.fake_ledger_rows import FakeLedgerRows, quiet_heartbeat_row
from tests.unit.handlers.scm.test_scm_duplicate_guard import (
    CREATE_ARGS,
    LANE,
    NEW_BRANCH,
    TARGET,
    TITLE,
    World,
    commit_edit,
    git,
    invoke,
)

pytestmark = pytest.mark.unit

PARENT = "fix/omn-21533-protocol-binding-race"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    built = World(tmp_path)
    empty = tmp_path / "no-overlays"
    empty.mkdir()
    monkeypatch.setenv("ONEX_PR_WATCHER_STATE", str(built.state))
    monkeypatch.setenv("ONEX_SCM_CLONE_ROOT", str(built.root))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(empty))
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
    return built


def open_prs(world: World, tips: dict[int, tuple[str, str]]) -> None:
    """Add open pull requests, each number with its branch name and head, to the watcher state."""
    state = json.loads(world.state.read_text())
    template = state["prs"]["omnibase_core#2159"]["facts"]
    for number, (branch, sha) in tips.items():
        state["prs"][f"omnibase_core#{number}"] = {
            "facts": {**template, "number": number, "head_ref": branch, "head_sha": sha}
        }
    world.state.write_text(json.dumps(state))


def record_sends(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Stand in for the bus call and keep what pr-create would have sent."""
    sent: list[object] = []

    def keep(*request: object, **_: object) -> int:
        sent.append(request)
        return 0

    monkeypatch.setattr(scm_cli, "_call_bus", keep)
    return sent


def snapshot(world: World) -> ModelPrDuplicateGuardRequest:
    return snapshot_module.read_request(
        repo=TARGET,
        head_ref=NEW_BRANCH,
        base="dev",
        title=TITLE,
        body="",
        lane=LANE,
        cause=None,
        watcher_state=world.state,
        ledger_reader=cast(
            "ProtocolLedgerRowsReader", FakeLedgerRows(lines=[quiet_heartbeat_row()])
        ),
        clone=world.root / "omnibase_core",
        worktree=world.lane,
    )


def git_processes(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    check: Callable[[World], object],
) -> Counter[str]:
    """How many git processes of each kind one duplicate check starts."""
    seen: Counter[str] = Counter()
    real = snapshot_module._run_git

    def counted(
        cwd: Path, args: tuple[str, ...], timeout: int, stdin: str | None
    ) -> str | None:
        seen[args[0]] += 1
        return real(cwd, args, timeout, stdin)

    monkeypatch.setattr(snapshot_module, "_run_git", counted)
    check(world)
    monkeypatch.setattr(snapshot_module, "_run_git", real)
    return seen


def test_twenty_more_open_pull_requests_start_no_more_git_reads_than_their_diffs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.lane_branch("src/metrics.py", 15)
    before = git_processes(world, monkeypatch, snapshot)
    sha = world.shas[2170]
    open_prs(world, {n: (f"feat/other-{n}", sha) for n in range(3000, 3020)})

    after = git_processes(world, monkeypatch, snapshot)

    assert after - before == Counter({"diff": 20})


def test_a_create_starts_no_more_git_reads_for_twenty_more_open_pull_requests(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.lane_branch("src/metrics.py", 15)
    sent = record_sends(monkeypatch)
    monkeypatch.chdir(world.lane)

    def create(_: World) -> None:
        invoke(CREATE_ARGS)

    before = git_processes(world, monkeypatch, create)
    sha = world.shas[2170]
    open_prs(world, {n: (f"feat/other-{n}", sha) for n in range(3000, 3020)})

    after = git_processes(world, monkeypatch, create)

    assert before["rev-list"] > 0
    assert after - before == Counter({"diff": 20})
    assert len(sent) == 2


def test_a_create_whose_git_does_not_answer_sends_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.lane_branch("src/metrics.py", 15)
    real = snapshot_module._run_git

    def silent(
        cwd: Path, args: tuple[str, ...], timeout: int, stdin: str | None
    ) -> str | None:
        return None if args[0] == "rev-list" else real(cwd, args, timeout, stdin)

    sent = record_sends(monkeypatch)
    monkeypatch.setattr(snapshot_module, "_run_git", silent)
    monkeypatch.chdir(world.lane)

    result = invoke(CREATE_ARGS)

    assert result.exit_code != 0
    assert "git did not answer" in result.stderr
    assert sent == []


def test_every_kind_of_relation_is_read_as_one_ancestor_check_each_reads_it(
    world: World,
) -> None:
    lane = world.lane
    git(lane, "checkout", "-q", "-b", NEW_BRANCH, f"origin/{PARENT}")
    followup = commit_edit(lane, "tests/test_binding.py", 71, "followup")
    head = commit_edit(lane, "src/metrics.py", 15, "the lane's own change")
    child = commit_edit(lane, "src/metrics.py", 16, "a child of the lane's change")
    git(lane, "checkout", "-q", "-B", "side", followup)
    sibling = commit_edit(lane, "src/metrics.py", 18, "beside the lane's change")
    git(lane, "merge", "-q", "--no-ff", head, "-m", "a merge that holds the lane's")
    merged = git(lane, "rev-parse", "HEAD")
    git(lane, "checkout", "-q", NEW_BRANCH)
    git(lane, "reset", "-q", "--hard", head)
    tips = {
        2200: ("parent-followup", followup),
        2201: ("same-commits", head),
        2202: ("child-branch", child),
        2203: ("sibling", sibling),
        2204: ("merge-of-both", merged),
        2205: ("never-fetched", "0" * 39 + "1"),
        2206: ("no-head-recorded", ""),
    }
    open_prs(world, tips)

    stacked = {pr.number: pr.stacked for pr in snapshot(world).open_prs}

    dirs = (lane, world.root / "omnibase_core")
    one_by_one = {
        number: any(
            sha != head
            and (
                snapshot_module._is_ancestor(dirs, sha, head)
                or snapshot_module._is_ancestor(dirs, head, sha)
            )
            for sha in (recorded,)
            if sha
        )
        for number, (_, recorded) in tips.items()
    }
    assert {n: stacked[n] for n in tips} == one_by_one
    assert one_by_one == {
        2200: True,
        2201: False,
        2202: True,
        2203: False,
        2204: True,
        2205: False,
        2206: False,
    }


def test_git_that_does_not_answer_leaves_the_check_undone_not_clear(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.lane_branch("src/metrics.py", 15)
    real = snapshot_module._run_git

    def silent(
        cwd: Path, args: tuple[str, ...], timeout: int, stdin: str | None
    ) -> str | None:
        return None if args[0] == "rev-list" else real(cwd, args, timeout, stdin)

    monkeypatch.setattr(snapshot_module, "_run_git", silent)

    with pytest.raises(
        snapshot_module.DuplicateGuardUncheckedError, match="git did not answer"
    ):
        snapshot(world)


def test_a_slow_create_says_what_it_is_doing_and_that_nothing_was_sent(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    def slow_check(**_: object) -> None:
        time.sleep(0.2)
        order.append("checked")

    def slow_call(*_: object, **__: object) -> int:
        time.sleep(0.2)
        order.append("sent")
        return 0

    monkeypatch.setattr(scm_cli, "slow_note_every_s", lambda: 0.05)
    monkeypatch.setattr(scm_cli, "refuse_or_continue", slow_check)
    monkeypatch.setattr(scm_cli, "_call_bus", slow_call)
    monkeypatch.chdir(world.lane)

    result = invoke(CREATE_ARGS)

    assert result.exit_code == 0, result.output
    assert order == ["checked", "sent"]
    notes = [line for line in result.stderr.splitlines() if "so far" in line]
    checking = [n for n in notes if "nothing has been sent" in n]
    waiting = [n for n in notes if "correlation" in n]
    assert checking
    assert waiting
    assert notes == checking + waiting


def test_a_quick_create_says_nothing_extra(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scm_cli, "refuse_or_continue", lambda **_: None)
    monkeypatch.setattr(scm_cli, "_call_bus", lambda *_, **__: 0)
    monkeypatch.chdir(world.lane)

    assert "so far" not in invoke(CREATE_ARGS).stderr


@pytest.mark.parametrize("read", ["cat-file", "for-each-ref"])
def test_a_create_with_any_silent_read_sends_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    world.lane_branch("src/metrics.py", 15)
    real = snapshot_module._run_git

    def silent(
        cwd: Path, args: tuple[str, ...], timeout: int, stdin: str | None
    ) -> str | None:
        return None if args[0] == read else real(cwd, args, timeout, stdin)

    sent = record_sends(monkeypatch)
    monkeypatch.setattr(snapshot_module, "_run_git", silent)
    monkeypatch.chdir(world.lane)

    result = invoke(CREATE_ARGS)

    print("SILENT", read, "exit", result.exit_code, "sent", len(sent))
    assert sent == []


def test_a_head_the_clone_gets_only_from_the_fetch_is_still_diffed(
    world: World,
) -> None:
    world.lane_branch("src/metrics.py", 15)
    seed = world.root.parent / "seed"
    git(seed, "checkout", "-q", "-b", "feat/late", "dev")
    sha = commit_edit(seed, "src/metrics.py", 15, "late")
    git(seed, "push", "-q", "origin", "HEAD:refs/pull/3000/head")
    open_prs(world, {3000: ("feat/late", sha)})

    found = {pr.number: pr.touch for pr in snapshot(world).open_prs}

    assert found[3000] is not None
