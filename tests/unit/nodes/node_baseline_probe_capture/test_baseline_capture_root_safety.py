"""Root-safety tests for baseline capture probes."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_baseline_compare.handlers.handler_baseline_compare import (
    ModelBaselineCompareRequest,
)
from omnimarket.nodes.node_baseline_probe_capture.handlers.handler_baseline_capture import (
    ModelBaselineCaptureRequest,
)
from omnimarket.nodes.node_baseline_probe_capture.handlers.probes import (
    probe_git_branches,
    probe_github_prs,
)


def test_baseline_capture_default_workspace_root_comes_from_env(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_HOME", "/tmp/omni-home-env")

    request = ModelBaselineCaptureRequest(baseline_id="root-safe", probes=[])

    assert request.workspace_root == "/tmp/omni-home-env"


def test_baseline_capture_default_workspace_root_fails_without_env(monkeypatch) -> None:
    monkeypatch.delenv("OMNI_HOME", raising=False)

    with pytest.raises(KeyError, match="OMNI_HOME"):
        ModelBaselineCaptureRequest(baseline_id="root-safe", probes=[])


def test_baseline_compare_default_workspace_root_comes_from_env(monkeypatch) -> None:
    monkeypatch.setenv("OMNI_HOME", "/tmp/omni-home-env")

    request = ModelBaselineCompareRequest(baseline_id="root-safe")

    assert request.workspace_root == "/tmp/omni-home-env"


@pytest.mark.asyncio
async def test_git_branch_probe_uses_workspace_root_worktrees(
    monkeypatch,
    tmp_path: Path,
) -> None:
    workspace_root = tmp_path / "workspace_root"
    repo_dir = workspace_root / "omni_worktrees" / "OMN-1" / "omnimarket"
    repo_dir.mkdir(parents=True)
    (repo_dir / ".git").write_text("gitdir: /tmp/gitdir\n", encoding="utf-8")
    monkeypatch.setattr(probe_git_branches, "_get_current_branch", lambda _path: "x")
    monkeypatch.setattr(probe_git_branches, "_get_branch_age_days", lambda _path: 1.0)

    result = await probe_git_branches.ProbeGitBranches().collect(str(workspace_root))

    assert len(result) == 1
    assert result[0].repo == "omnimarket"
    assert result[0].worktree_path == str(repo_dir)


@pytest.mark.asyncio
async def test_github_pr_probe_omits_omninode_infra_by_default(monkeypatch) -> None:
    requested_repos: list[str] = []

    def fake_run(args, **_kwargs):
        requested_repos.append(args[args.index("--repo") + 1])
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    await probe_github_prs.ProbeGitHubPRs().collect("/tmp/workspace_root")

    # Exactly the default list, so no repository outside it is ever asked for.
    assert requested_repos == list(probe_github_prs._DEFAULT_OMNINODE_REPOS)
    assert "OmniNode-ai/omnimarket" in requested_repos


def test_github_pr_probe_rejects_bare_string_repo_allowlist() -> None:
    with pytest.raises(TypeError, match="sequence of repo names"):
        probe_github_prs.ProbeGitHubPRs("OmniNode-ai/omnimarket")
