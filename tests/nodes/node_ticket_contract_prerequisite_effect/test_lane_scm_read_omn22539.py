# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket hook reads the open pull request through the source-control node (OMN-22539).

Recorded case: inside a lane the gh shim refuses ``gh pr list``, so the hook fell
back to the branch's commit subjects, took a stale ticket from an old commit and
refused the push (omnimarket#7510 cited OMN-15739 that way).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.nodes.node_ticket_contract_prerequisite_effect.test_open_pr_title_omn27176 import (
    NEW,
    OLD,
    _contract,
    _git,
    _hook,
)

pytestmark = pytest.mark.unit
BRANCH = "lane-branch"


def _lane_bin(tmp_path: Path, prs: list[dict[str, str]] | None) -> str:
    """A PATH where ``gh`` is refused and ``onex scm pr-list`` answers ``prs``.

    ``prs`` None makes the node unreadable too (exit 1, no output).
    """
    bin_dir = tmp_path / "lane-bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text("#!/bin/sh\necho 'gh is refused from a lane' >&2\nexit 1\n")
    gh.chmod(0o755)
    reply = tmp_path / "scm-reply.json"
    reply.write_text(
        json.dumps({"verb": "pr-list", "result": {"count": 0, "prs": prs or []}})
    )
    onex = bin_dir / "onex"
    body = (
        f"cat '{reply}'\nexit 0\n"
        if prs is not None
        else "echo 'scm unreadable' >&2\nexit 1\n"
    )
    onex.write_text(
        '#!/bin/sh\nif [ "$1" = scm ] && [ "$2" = pr-list ]; then\n'
        + body
        + "fi\nexit 0\n"
    )
    onex.chmod(0o755)
    return f"{bin_dir}{os.pathsep}{os.environ['PATH']}"


def _repo(tmp_path: Path, subjects: list[tuple[str, str]]) -> Path:
    """A branch whose commits (oldest first) each cite a ticket and carry its contract."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _git(
        repo, "remote", "add", "origin", "https://github.com/OmniNode-ai/omnimarket.git"
    )
    (repo / "README.md").write_text("base\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(repo, "switch", "-q", "-c", BRANCH)
    for index, (ticket, contract) in enumerate(subjects):
        (repo / "contracts").mkdir(exist_ok=True)
        if contract:
            (repo / "contracts" / f"{ticket}.yaml").write_text(contract)
        (repo / f"f{index}.txt").write_text(f"{index}\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", f"fix({ticket}): step {index}")
    return repo


def test_refused_gh_still_resolves_the_pr_ticket_through_the_node(
    tmp_path: Path,
) -> None:
    """gh is refused; the node names a PR retitled to NEW, which has no contract."""
    repo = _repo(tmp_path, [(OLD, _contract(OLD))])
    path = _lane_bin(tmp_path, [{"title": f"fix({NEW}): retitled", "head_ref": BRANCH}])
    result = _hook(repo, path)
    assert result.returncode != 0, result.stderr
    assert NEW in result.stderr


def test_node_answer_for_another_branch_is_ignored(tmp_path: Path) -> None:
    repo = _repo(tmp_path, [(OLD, _contract(OLD))])
    path = _lane_bin(
        tmp_path, [{"title": f"fix({NEW}): other", "head_ref": "elsewhere"}]
    )
    result = _hook(repo, path)
    assert result.returncode == 0, result.stderr


def test_oldest_commit_ticket_does_not_decide_when_pr_title_names_another(
    tmp_path: Path,
) -> None:
    """The oldest commit cites OLD (no contract); the PR title cites NEW (has one)."""
    repo = _repo(tmp_path, [(OLD, ""), (NEW, _contract(NEW))])
    path = _lane_bin(tmp_path, [{"title": f"fix({NEW}): change", "head_ref": BRANCH}])
    result = _hook(repo, path)
    assert result.returncode == 0, result.stderr


def test_unreadable_pr_falls_back_to_newest_commit_not_the_oldest(
    tmp_path: Path,
) -> None:
    """No PR reading at all: the newest subject (NEW, contract present) stands."""
    repo = _repo(tmp_path, [(OLD, ""), (NEW, _contract(NEW))])
    path = _lane_bin(tmp_path, None)
    result = _hook(repo, path)
    assert result.returncode == 0, result.stderr


def test_unreadable_pr_newest_commit_without_contract_is_still_refused(
    tmp_path: Path,
) -> None:
    """Positive control: the fallback still refuses the newest ticket's missing contract."""
    repo = _repo(tmp_path, [(OLD, _contract(OLD)), (NEW, "")])
    path = _lane_bin(tmp_path, None)
    result = _hook(repo, path)
    assert result.returncode != 0, result.stderr
    assert NEW in result.stderr


def test_nothing_readable_refuses_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither the PR nor the newest commit subject can be read: refuse, naming the hook."""
    from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers import (
        handler_ticket_contract_prerequisite as handler,
    )

    repo = _repo(tmp_path, [(OLD, _contract(OLD))])
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PATH", _lane_bin(tmp_path, None))
    real_git = handler._git

    def failing_log(*args: str) -> str:
        if args[0] == "log" and "-n" in args:
            raise subprocess.CalledProcessError(128, ["git", *args])
        return real_git(*args)

    monkeypatch.setattr(handler, "_git", failing_log)
    failures = handler.check("HEAD", "origin/dev")
    assert len(failures) == 1
    assert "ticket-contract-prerequisite" in failures[0]
    assert "newest commit subject" in failures[0]
