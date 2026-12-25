# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pre-push ticket hook judges the open pull request title (OMN-27176).

Recorded case: omnimarket#7446 and #7510 kept a branch named for an older ticket
after a retitle to a newer one; the hand-off gate read the title, the hook read the
branch, and the push passed one and failed the other.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = pytest.mark.unit
OLD = "OMN-20864"
NEW = "OMN-27176"
ROOT = Path(__file__).resolve().parents[3]
MODULE = "omnimarket.nodes.node_ticket_contract_prerequisite_effect"


def _env(path: str) -> dict[str, str]:
    return {
        **os.environ,
        "PATH": path,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "PYTHONPATH": str(ROOT / "src"),
    }


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=scrub_git_location_env(_env(os.environ["PATH"])),
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


def _contract(ticket: str) -> str:
    return yaml.safe_dump(
        {
            "ticket_id": ticket,
            "requirements": [{"acceptance": [{"id": "AC1", "statement": "check"}]}],
            "dod_evidence": [
                {
                    "id": "unit",
                    "binds_ac": ["AC1"],
                    "checks": [
                        {
                            "check_type": "test_passes",
                            "check_value": "uv run pytest tests/test_x.py -q",
                        }
                    ],
                }
            ],
        }
    )


def _worker(tmp_path: Path, branch: str) -> Path:
    """A branch named for ``OLD`` carrying only OLD's contract; NEW has none."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    (repo / "README.md").write_text("base\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(repo, "switch", "-q", "-c", branch)
    (repo / "contracts").mkdir()
    (repo / "contracts" / f"{OLD}.yaml").write_text(_contract(OLD))
    (repo / "docs").mkdir()
    (repo / "docs" / "change.md").write_text("change\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", f"fix({OLD}): change")
    return repo


def _fake_gh(tmp_path: Path, stdout: str, rc: int = 0) -> str:
    """A ``gh`` on PATH answering ``pr list``; returns the PATH to use."""
    bin_dir = tmp_path / "gh-bin"
    bin_dir.mkdir()
    reply = tmp_path / "gh-reply.json"
    reply.write_text(stdout)
    gh = bin_dir / "gh"
    gh.write_text(f"#!/bin/sh\ncat '{reply}'\nexit {rc}\n")
    gh.chmod(0o755)
    onex = bin_dir / "onex"
    onex.write_text("#!/bin/sh\nexit 0\n")
    onex.chmod(0o755)
    return f"{bin_dir}{os.pathsep}{os.environ['PATH']}"


def _hook(repo: Path, path: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", MODULE],
        cwd=repo,
        env=scrub_git_location_env(_env(path)),
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_ticket_contract_prerequisite_takes_open_pr_title(tmp_path: Path) -> None:
    repo = _worker(tmp_path, f"{OLD.lower()}-old")
    path = _fake_gh(tmp_path, f'[{{"title": "fix({NEW}): retitled change"}}]')
    result = _hook(repo, path)
    assert result.returncode != 0, result.stderr
    assert NEW in result.stderr


def test_ticket_contract_prerequisite_no_open_pr_keeps_branch_rule(
    tmp_path: Path,
) -> None:
    repo = _worker(tmp_path, f"{OLD.lower()}-old")
    path = _fake_gh(tmp_path, "[]")
    result = _hook(repo, path)
    assert result.returncode == 0, result.stderr


def test_ticket_contract_prerequisite_no_open_pr_unreadable_keeps_branch_rule(
    tmp_path: Path,
) -> None:
    repo = _worker(tmp_path, f"{OLD.lower()}-old")
    path = _fake_gh(tmp_path, "", rc=1)
    result = _hook(repo, path)
    assert result.returncode == 0, result.stderr


def test_ticket_contract_prerequisite_no_open_pr_branch_fails_without_contract(
    tmp_path: Path,
) -> None:
    """Positive control: the branch rule still refuses a ticket with no contract."""
    repo = _worker(tmp_path, f"{NEW.lower()}-new")
    path = _fake_gh(tmp_path, "[]")
    result = _hook(repo, path)
    assert result.returncode != 0, result.stderr
    assert NEW in result.stderr
