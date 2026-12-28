# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts node reads a change from git, and the check node judges the file it wrote (OMN-28642)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelCanonicalArchitectureCheckRequest,
    ModelCanonicalArchitectureCheckResult,
)
from omnimarket.nodes.node_canonical_architecture_check_compute.handlers.handler_canonical_architecture_check_compute import (
    HandlerCanonicalArchitectureCheckCompute,
)
from omnimarket.nodes.node_canonical_architecture_facts_effect.handlers.handler_canonical_architecture_facts_effect import (
    HandlerCanonicalArchitectureFactsEffect,
)
from omnimarket.nodes.node_canonical_architecture_facts_effect.models.model_canonical_architecture_facts import (
    ModelCanonicalArchitectureFactsRequest,
    ModelCanonicalArchitectureFactsResult,
)

pytestmark = pytest.mark.unit

BEFORE_GO_LIVE, AFTER_GO_LIVE = "2001-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
NODE = "src/pkg/nodes/node_sample_compute"
HELPER = "def pick(rows):\n    return rows[:3]\n"


def _git(root: Path, *args: str, written: str = AFTER_GO_LIVE) -> str:
    identity = ("-c", "user.email=ci@example.invalid", "-c", "user.name=ci")
    return subprocess.run(
        ["git", "-C", str(root), *identity, *args],
        check=True,
        capture_output=True,
        text=True,
        env={**scrub_git_location_env(os.environ), "GIT_AUTHOR_DATE": written},
    ).stdout


def _write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "dev")
    _write(root, f"{NODE}/contract.yaml", "handler:\n  class: HandlerSample\n")
    _write(root, f"{NODE}/handlers/rules.py", HELPER)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fix(x): the first state")
    _git(root, "checkout", "-q", "-b", "work")
    return root


def _facts(
    root: Path,
    head: str = "HEAD",
    base: str = "dev",
    since: str = "",
    opened_at: str = "",
) -> ModelCanonicalArchitectureFactsResult:
    return HandlerCanonicalArchitectureFactsEffect().handle(
        ModelCanonicalArchitectureFactsRequest(
            root=str(root),
            base=base,
            head=head,
            since=since,
            opened_at=opened_at,
            output="out/facts.json",
        )
    )


def _judged(root: Path) -> ModelCanonicalArchitectureCheckResult:
    text = (root / "out/facts.json").read_text(encoding="utf-8")
    return HandlerCanonicalArchitectureCheckCompute().handle(
        ModelCanonicalArchitectureCheckRequest.model_validate_json(text)
    )


def test_a_planted_helper_is_refused_from_the_git_history(repo: Path) -> None:
    _write(repo, f"{NODE}/handlers/more.py", HELPER)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: a helper")
    facts = _facts(repo)
    assert (facts.status, facts.changes_read) == ("completed", 1)
    assert facts.output == "out/facts.json"
    assert facts.merge_base == _git(repo, "rev-parse", "dev").strip()
    result = _judged(repo)
    assert [(f.path, f.rule) for f in result.findings] == [
        (f"{NODE}/handlers/more.py", "helper-module")
    ]


def test_staged_files_are_read_and_unstaged_ones_are_not(repo: Path) -> None:
    _write(repo, "scripts/staged.py", HELPER)
    _write(repo, "scripts/loose.py", HELPER)
    _git(repo, "add", "scripts/staged.py")
    assert _facts(repo, head="").changes_read == 1
    assert [f.path for f in _judged(repo).findings] == ["scripts/staged.py"]


def test_what_the_base_branch_gained_since_is_not_the_changes_doing(repo: Path) -> None:
    _git(repo, "checkout", "-q", "dev")
    _write(repo, "scripts/other.py", HELPER)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: another change")
    _git(repo, "checkout", "-q", "work")
    assert _facts(repo).changes_read == 0
    _git(repo, "merge", "-q", "--no-commit", "--no-ff", "dev")
    assert _facts(repo, head="").changes_read == 0


def test_a_change_that_adds_nothing_passes_however_old_its_pull_request_is(
    repo: Path,
) -> None:
    """The run is joined to the base branch of today; comparing with the pull request's own older base charges it with the difference."""
    opened_on = _git(repo, "rev-parse", "dev").strip()
    _write(repo, "notes.txt", "n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "docs: notes")
    _git(repo, "checkout", "-q", "dev")
    _write(repo, "scripts/merged_since.py", HELPER)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: another change")
    _git(repo, "checkout", "-q", "--detach", "dev")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge work into dev", "work")
    assert _facts(repo, base="dev").changes_read == 0
    assert _judged(repo).status == "passed"
    _facts(repo, base=opened_on)
    assert [f.path for f in _judged(repo).findings] == ["scripts/merged_since.py"]


def test_a_change_opened_before_go_live_is_named_and_not_refused(repo: Path) -> None:
    _write(repo, "scripts/old.py", HELPER)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: begun early", written=BEFORE_GO_LIVE)
    _write(repo, "scripts/new.py", HELPER)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: went on later")
    _facts(repo)
    result = _judged(repo)
    assert result.status == "passed"
    assert [f.path for f in result.findings] == ["scripts/new.py", "scripts/old.py"]
    _facts(repo, opened_at=AFTER_GO_LIVE)
    assert _judged(repo).status == "failed"


def test_the_go_live_day_of_the_merge_base_counts(repo: Path) -> None:
    contract = "src/omnimarket/nodes/node_canonical_architecture_facts_effect/contract.yaml"  # fmt: skip
    own = (Path(__file__).resolve().parents[3] / contract).read_text(encoding="utf-8")
    _git(repo, "checkout", "-q", "dev")
    _write(repo, contract, own)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ci: the check goes live")
    _git(repo, "checkout", "-q", "-b", "postpones")
    day = yaml.safe_load(own)["config"]["architecture_facts"]["policy"]["go_live_at"][0]
    _write(repo, contract, own.replace(day, "2200-01-01T00:00:00Z"))
    _write(repo, "scripts/new.py", HELPER)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ci: later")
    _facts(repo)
    assert _judged(repo).status == "failed"


def test_a_moved_helper_keeps_its_old_size(repo: Path) -> None:
    _git(repo, "mv", f"{NODE}/handlers/rules.py", f"{NODE}/picking.py")
    _git(repo, "commit", "-q", "-m", "chore: move")
    assert _facts(repo).changes_read == 1
    assert _judged(repo).status == "passed"


def test_a_revision_that_cannot_be_read_fails_and_writes_nothing(repo: Path) -> None:
    facts = _facts(repo, base="no-such-branch")
    assert facts.status == "failed"
    assert "could not be read" in facts.error_message
    assert not (repo / "out/facts.json").exists()


def test_repair_share_is_read_from_the_log(repo: Path) -> None:
    _write(repo, f"{NODE}/contract.yaml", "handler:\n  class: HandlerSample\nx: 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fix(x): a contract repair")
    _write(repo, "notes.txt", "n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "docs: notes")
    assert _facts(repo, since="2001-01-01").commits_read == 2
    (week,) = _judged(repo).shares
    assert (week.node_repairs, week.canonical_repairs) == (2, 1)
