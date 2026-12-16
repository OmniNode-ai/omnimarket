# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for HandlerRemoteLanePrepare covering the three contract rules.

Each rule is exercised with a golden case and targeted edge cases.
The handler is pure, so every test builds its input by hand, calls
``handle`` once, and reads the result off.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_remote_lane_prepare_compute.handlers.handler_remote_lane_prepare import (
    HandlerRemoteLanePrepare,
)
from omnimarket.nodes.node_remote_lane_prepare_compute.models.model_remote_lane_prepare import (
    ModelPrepareClone,
    ModelRemoteLanePrepareRequest,
)

VALID_SHA = "a" * 40
VALID_MERGE_BASE = "b" * 40


def _request(
    *,
    pr_state: str = "open",
    pull_head_branches: int | None = 1,
    clones: tuple[ModelPrepareClone, ...] = (),
    probe_sha: str | None = VALID_SHA,
    probe_sha_on_remote_branch: bool | None = True,
    merge_base_with_default: str | None = VALID_MERGE_BASE,
) -> ModelRemoteLanePrepareRequest:
    """A valid request, defaulted to the golden case."""
    return ModelRemoteLanePrepareRequest(
        pr_state=pr_state,
        pull_head_branches=pull_head_branches,
        clones=clones,
        probe_sha=probe_sha,
        probe_sha_on_remote_branch=probe_sha_on_remote_branch,
        merge_base_with_default=merge_base_with_default,
    )


# ---------------------------------------------------------------------------
# Rule 1: PR state and branch count determine proceed vs pr-closed
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_open_with_branches_proceeds() -> None:
    """Golden: open PR with branches > 0 gives proceed, not terminal."""
    result = HandlerRemoteLanePrepare().handle(
        _request(pr_state="open", pull_head_branches=1)
    )
    assert result.pr_verdict == "proceed"
    assert result.terminal is False
    assert result.close_queue_line is False
    assert result.retryable is True
    assert "pr-closed" not in result.reasons


@pytest.mark.unit
def test_merged_pr_is_closed() -> None:
    """Rule 1: merged PR gives pr-closed, terminal, close queue line."""
    result = HandlerRemoteLanePrepare().handle(
        _request(pr_state="merged", pull_head_branches=1)
    )
    assert result.pr_verdict == "pr-closed"
    assert result.terminal is True
    assert result.close_queue_line is True
    assert result.retryable is False
    assert "pr-closed" in result.reasons


@pytest.mark.unit
def test_closed_pr_is_closed() -> None:
    """Rule 1: closed PR gives pr-closed, terminal, close queue line."""
    result = HandlerRemoteLanePrepare().handle(
        _request(pr_state="closed", pull_head_branches=1)
    )
    assert result.pr_verdict == "pr-closed"
    assert result.terminal is True
    assert result.close_queue_line is True
    assert result.retryable is False
    assert "pr-closed" in result.reasons


@pytest.mark.unit
def test_open_with_zero_branches_is_closed() -> None:
    """Rule 1: open PR with pull_head_branches == 0 gives pr-closed."""
    result = HandlerRemoteLanePrepare().handle(
        _request(pr_state="open", pull_head_branches=0)
    )
    assert result.pr_verdict == "pr-closed"
    assert result.terminal is True
    assert result.close_queue_line is True
    assert result.retryable is False
    assert "pr-closed" in result.reasons


@pytest.mark.unit
def test_unknown_with_none_branches_proceeds() -> None:
    """Rule 1: unknown PR state with None branches gives proceed."""
    result = HandlerRemoteLanePrepare().handle(
        _request(pr_state="unknown", pull_head_branches=None)
    )
    assert result.pr_verdict == "proceed"
    assert result.terminal is False
    assert result.retryable is True
    assert "pr-closed" not in result.reasons


# ---------------------------------------------------------------------------
# Rule 2: Clone read mode is determined by core_bare and dot_git_is_dir
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_core_bare_true_dot_git_dir_true_reads_working_tree() -> None:
    """Rule 2: core_bare=True and dot_git_is_dir=True gives working-tree."""
    clone = ModelPrepareClone(
        name="repo-a",
        core_bare=True,
        dot_git_is_dir=True,
        toplevel_resolves=True,
    )
    result = HandlerRemoteLanePrepare().handle(_request(clones=(clone,)))
    assert len(result.clone_reads) == 1
    assert result.clone_reads[0].name == "repo-a"
    assert result.clone_reads[0].mode == "working-tree"


@pytest.mark.unit
def test_core_bare_true_dot_git_dir_false_reads_bare() -> None:
    """Rule 2: core_bare=True and dot_git_is_dir=False gives bare."""
    clone = ModelPrepareClone(
        name="repo-b",
        core_bare=True,
        dot_git_is_dir=False,
        toplevel_resolves=True,
    )
    result = HandlerRemoteLanePrepare().handle(_request(clones=(clone,)))
    assert len(result.clone_reads) == 1
    assert result.clone_reads[0].name == "repo-b"
    assert result.clone_reads[0].mode == "bare"


@pytest.mark.unit
def test_core_bare_false_reads_normal() -> None:
    """Rule 2: core_bare=False gives normal regardless of dot_git_is_dir."""
    clone = ModelPrepareClone(
        name="repo-c",
        core_bare=False,
        dot_git_is_dir=True,
        toplevel_resolves=True,
    )
    result = HandlerRemoteLanePrepare().handle(_request(clones=(clone,)))
    assert len(result.clone_reads) == 1
    assert result.clone_reads[0].name == "repo-c"
    assert result.clone_reads[0].mode == "normal"


@pytest.mark.unit
def test_multiple_clones_each_get_correct_mode() -> None:
    """Rule 2: multiple clones are each resolved independently."""
    clones = (
        ModelPrepareClone(
            name="wt", core_bare=True, dot_git_is_dir=True, toplevel_resolves=True
        ),
        ModelPrepareClone(
            name="bare", core_bare=True, dot_git_is_dir=False, toplevel_resolves=True
        ),
        ModelPrepareClone(
            name="norm", core_bare=False, dot_git_is_dir=False, toplevel_resolves=True
        ),
    )
    result = HandlerRemoteLanePrepare().handle(_request(clones=clones))
    modes = {cr.name: cr.mode for cr in result.clone_reads}
    assert modes == {"wt": "working-tree", "bare": "bare", "norm": "normal"}


# ---------------------------------------------------------------------------
# Rule 3: Probe ref resolution
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_probe_sha_on_remote_branch_gives_sha_source() -> None:
    """Golden: probe_sha held on remote branch gives sha itself, source sha."""
    result = HandlerRemoteLanePrepare().handle(
        _request(probe_sha=VALID_SHA, probe_sha_on_remote_branch=True)
    )
    assert result.probe_ref == VALID_SHA
    assert result.probe_ref_source == "sha"


@pytest.mark.unit
def test_probe_sha_unread_gives_sha_source() -> None:
    """Rule 3: probe_sha_on_remote_branch=None (unread) gives sha itself."""
    result = HandlerRemoteLanePrepare().handle(
        _request(probe_sha=VALID_SHA, probe_sha_on_remote_branch=None)
    )
    assert result.probe_ref == VALID_SHA
    assert result.probe_ref_source == "sha"


@pytest.mark.unit
def test_probe_sha_not_on_remote_branch_gives_merge_base() -> None:
    """Rule 3: probe_sha not on remote branch falls back to merge base."""
    result = HandlerRemoteLanePrepare().handle(
        _request(
            probe_sha=VALID_SHA,
            probe_sha_on_remote_branch=False,
            merge_base_with_default=VALID_MERGE_BASE,
        )
    )
    assert result.probe_ref == VALID_MERGE_BASE
    assert result.probe_ref_source == "merge-base"


@pytest.mark.unit
def test_probe_sha_unheld_no_merge_base_gives_none() -> None:
    """Rule 3: probe_sha unheld with no merge base gives None, source none."""
    result = HandlerRemoteLanePrepare().handle(
        _request(
            probe_sha=VALID_SHA,
            probe_sha_on_remote_branch=False,
            merge_base_with_default=None,
        )
    )
    assert result.probe_ref is None
    assert result.probe_ref_source == "none"
    assert "probe-sha-unheld-no-merge-base" in result.reasons


@pytest.mark.unit
def test_probe_sha_none_gives_none_source() -> None:
    """Rule 3: probe_sha=None gives probe_ref None, source none."""
    result = HandlerRemoteLanePrepare().handle(
        _request(probe_sha=None, probe_sha_on_remote_branch=None)
    )
    assert result.probe_ref is None
    assert result.probe_ref_source == "none"
