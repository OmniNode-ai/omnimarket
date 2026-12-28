# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the pinned release validator from the hook and CI on an equal-version tree."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from tests.ci.lint_jobs import check_job

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CORE_URL = "https://github.com/OmniNode-ai/omnibase_core"
STEP_NAME = "No code merged onto a published version without a bump (OMN-16344)"


def _hook() -> tuple[str, list[str]]:
    config = yaml.safe_load(PRE_COMMIT_CONFIG.read_text(encoding="utf-8"))
    found = [
        (str(repo["rev"]), [str(arg) for arg in hook.get("args", [])])
        for repo in config["repos"]
        if repo["repo"] == CORE_URL
        for hook in repo.get("hooks") or []
        if hook["id"] == "check-release-identity"
    ]
    assert len(found) == 1
    return found[0]


def _gate_step() -> dict[str, Any]:
    workflow = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
    (step,) = check_job(workflow, "release-identity-gate")["steps"]
    assert STEP_NAME in step["run"]
    return dict(step)


def _git(root: Path, *argv: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv],
        cwd=root,
        env=scrub_git_location_env(os.environ),
        check=True,
        capture_output=True,
        timeout=30,
    )


@pytest.fixture
def equal_version_repo(tmp_path: Path) -> Path:
    """Change packaged source after the v1.0.0 tag, with local CI base refs."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "1.0.0"\n', encoding="utf-8"
    )
    example = root / "src" / "example.py"
    example.write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "add", "pyproject.toml", "src/example.py")
    _git(root, "commit", "-q", "-m", "release 1.0.0")
    _git(root, "tag", "v1.0.0")
    _git(root, "branch", "main")
    _git(root, "switch", "-qc", "feature")
    _git(root, "remote", "add", "origin", ".")
    example.write_text("VALUE = 2\n", encoding="utf-8")
    _git(root, "add", "src/example.py")
    _git(root, "commit", "-q", "-m", "change packaged source at the published version")
    (root / PRE_COMMIT_CONFIG.name).write_bytes(PRE_COMMIT_CONFIG.read_bytes())
    return root


def _run_gate(
    root: Path, ref: str, base: str, head: str, *, release_pr: bool = False
) -> subprocess.CompletedProcess[str]:
    env = scrub_git_location_env(os.environ)
    env.update(
        GITHUB_REF=ref,
        BASE_REF=base,
        HEAD_REF=head,
        RELEASE_PR="true" if release_pr else "false",
    )
    return subprocess.run(
        ["bash", "-c", _gate_step()["run"]],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_hook_runs_in_branch_context_at_a_dev_merge_tag() -> None:
    rev, args = _hook()
    assert re.fullmatch(r"dev-\d{14}-[0-9a-f]{12}", rev)
    assert args == ["--root", ".", "--context", "branch"]


def test_ci_gate_matches_the_auto_tag_release_pr_predicate() -> None:
    auto_tag = yaml.safe_load(
        (WORKFLOWS / "auto-tag-on-merge.yml").read_text(encoding="utf-8")
    )
    release_pr = _gate_step()["env"]["RELEASE_PR"].strip()
    predicate = " ".join(release_pr.removeprefix("${{").removesuffix("}}").split())
    # OMN-27971: the predicate is decided by the job's first step, so a closed pull
    # request that is no release ends green instead of leaving a skipped job row.
    decide = auto_tag["jobs"]["auto-tag"]["steps"][0]["env"]["IS_RELEASE_PR"]
    tag_condition = " ".join(
        decide.strip().removeprefix("${{").removesuffix("}}").split()
    )
    assert tag_condition.endswith(f"&& ({predicate})")


def test_branch_commit_at_equal_version_passes_with_the_hook_args(
    equal_version_repo: Path,
) -> None:
    rev, args = _hook()
    result = subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--with",
            f"omnibase-core @ git+{CORE_URL}@{rev}",
            "python",
            "-m",
            "omnibase_core.nodes.node_release_identity_check_compute."
            "runtime_release_identity_check",
            *args,
            "src/example.py",
        ],
        cwd=equal_version_repo,
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("ref", "head"),
    [
        pytest.param("refs/pull/9/merge", "feature", id="feature-pr"),
        pytest.param("refs/heads/dev", "", id="dev-push"),
        pytest.param("refs/heads/gh-readonly-queue/dev/pr-9", "", id="dev-merge-queue"),
    ],
)
def test_ci_branch_at_equal_version_passes(
    equal_version_repo: Path, ref: str, head: str
) -> None:
    result = _run_gate(equal_version_repo, ref, "dev", head)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "release-identity context: branch" in result.stdout


@pytest.mark.parametrize(
    ("ref", "base", "head", "release_pr"),
    [
        pytest.param("refs/tags/v1.0.0", "dev", "", False, id="tag"),
        pytest.param("refs/heads/main", "main", "", False, id="main-push"),
        pytest.param("refs/pull/9/merge", "main", "dev", False, id="main-pr"),
        pytest.param(
            "refs/pull/9/merge", "dev", "release/1.0.1", False, id="release-ref"
        ),
        pytest.param(
            "refs/pull/9/merge", "dev", "feature", True, id="auto-tag-release-pr"
        ),
    ],
)
def test_release_ref_at_equal_version_is_refused(
    equal_version_repo: Path, ref: str, base: str, head: str, release_pr: bool
) -> None:
    result = _run_gate(equal_version_repo, ref, base, head, release_pr=release_pr)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "release-identity context: release" in result.stdout
    assert "NOT ahead of the latest published version 1.0.0" in result.stderr, (
        result.stdout + result.stderr
    )
