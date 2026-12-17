# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Snapshot-effect tests for the merged-tree shared-area hold (OMN-27385).

Each test builds a throwaway git repo, creates a PR branch with a commit, then adds a later
main commit. The merged-tree reader is wired into HandlerPrLandingSnapshot to fill facts,
and decide_landing is called on the resulting record.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_pr_landing_decision_compute.adapters.merged_tree_check import (
    build_clone_merged_tree_reader,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingLandSkipReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_pr_landing_snapshot import (
    HandlerPrLandingSnapshot,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
    InMemoryLandingFactsSource,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_landing_snapshot import (
    ModelLandingSnapshotRequest,
)

pytestmark = pytest.mark.unit

REPO = "omnimarket"
PR_ID = f"OmniNode-ai/{REPO}#42"
HEAD_SHA = "12e5044971c3cf2dd1160b14c35bd0d63c920578"


def _g(repo: Path, *args: str) -> str:
    """Run a git command inside *repo* with deterministic identity."""
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return result.stdout.strip()


def _commit(repo: Path, rel: str, text: str) -> str:
    """Write *rel*, stage it, commit, and return the resulting sha."""
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _g(repo, "add", rel)
    _g(repo, "commit", "-m", f"touch {rel}")
    return _g(repo, "rev-parse", "HEAD")


def _init_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """Create a repo on *main* with one initial commit, a PR branch off main, and a later main commit.

    Returns (repo_path, pr_head_sha, main_head_sha).
    """
    repo = tmp_path / REPO
    repo.mkdir()
    _g(repo, "init", "-b", "main")

    # Initial commit on main so the branch has a parent.
    _commit(repo, "README.md", "# init\n")

    # PR branch with one commit touching the PR file.
    _g(repo, "checkout", "-b", "pr-branch")
    pr_head = _commit(
        repo, "src/omnimarket/nodes/node_alpha/contract.yaml", "pr change\n"
    )

    # Back to main with a later commit.
    _g(repo, "checkout", "main")
    main_head = _commit(
        repo, "src/omnimarket/nodes/node_alpha/handler.py", "main change\n"
    )

    # Set refs/remotes/origin/HEAD so the reader can resolve the base branch.
    _g(repo, "update-ref", "refs/remotes/origin/main", main_head)
    _g(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    return repo, pr_head, main_head


def _snapshot_facts(
    clone_root: Path,
    tick: int,
    *,
    head_sha: str = HEAD_SHA,
) -> ModelLandingFacts:
    """Run the snapshot handler with the clone-based reader and return the resulting facts."""
    reader = build_clone_merged_tree_reader(clone_root)
    facts_source = InMemoryLandingFactsSource(
        {
            tick: ModelLandingFacts.model_validate(
                {
                    "tick": tick,
                    "observed_at": "2026-12-09T20:30:00+00:00",
                    "prs": [
                        {
                            "pr": PR_ID,
                            "head_sha": head_sha,
                            "state": "open",
                            "ci": "green",
                            "merge_state": "clean",
                            "created_at": "2026-12-09T19:00:00Z",
                        }
                    ],
                    "state": {"last_tick": tick - 1, "records": []},
                }
            )
        }
    )
    handler = HandlerPrLandingSnapshot(
        facts_source=facts_source,
        merged_tree_read=reader,
    )
    result = handler.handle(
        ModelLandingSnapshotRequest(correlation_id=uuid4(), tick=tick)
    )
    assert result.record is not None
    return result.record.facts


def _merges(facts: ModelLandingFacts) -> list[str]:
    return [
        a.head_sha or ""
        for a in decide_landing(facts).actions
        if a.kind is EnumLandingActionKind.MERGE and a.subject == PR_ID
    ]


def _skip(facts: ModelLandingFacts) -> EnumLandingLandSkipReason | None:
    rows = [s for s in decide_landing(facts).land_skips if s.pr == PR_ID]
    return rows[0].reason if rows else None


def test_landing_hold_shared_area_holds_until_merged_tree_passes(
    tmp_path: Path,
) -> None:
    """PR touches node_alpha/contract.yaml, main later touched node_alpha/handler.py.

    The shared area (node:node_alpha) triggers a hold with MERGED_TREE_NEEDED.
    """
    _repo, pr_head, _main_head = _init_repo(tmp_path)
    facts = _snapshot_facts(tmp_path, tick=1, head_sha=pr_head)

    assert _merges(facts) == []
    assert _skip(facts) is EnumLandingLandSkipReason.MERGED_TREE_NEEDED


def test_landing_hold_shared_area_no_overlap_merges(tmp_path: Path) -> None:
    """PR touches node_alpha/contract.yaml, main later touched docs/notes.md.

    No shared area, so the PR merges at its head.
    """
    repo = tmp_path / REPO
    repo.mkdir()
    _g(repo, "init", "-b", "main")
    _commit(repo, "README.md", "# init\n")

    _g(repo, "checkout", "-b", "pr-branch")
    pr_head = _commit(
        repo, "src/omnimarket/nodes/node_alpha/contract.yaml", "pr change\n"
    )

    _g(repo, "checkout", "main")
    main_head = _commit(repo, "docs/notes.md", "docs update\n")

    _g(repo, "update-ref", "refs/remotes/origin/main", main_head)
    _g(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    facts = _snapshot_facts(tmp_path, tick=1, head_sha=pr_head)

    assert _merges(facts) == [pr_head]
    assert _skip(facts) is None


def test_landing_hold_shared_area_unread_fact_holds(tmp_path: Path) -> None:
    """When the clone or head is missing the reader returns None, yielding MERGED_TREE_UNREAD."""
    clone_root = tmp_path / "empty_clone_root"
    clone_root.mkdir()

    facts = _snapshot_facts(clone_root, tick=1, head_sha=HEAD_SHA)

    assert _merges(facts) == []
    assert _skip(facts) is EnumLandingLandSkipReason.MERGED_TREE_UNREAD
