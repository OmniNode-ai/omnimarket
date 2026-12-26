# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20304: the committed pre-commit config runs canonical-file-shape at the
pre-commit stage, so a staged file that adds a new type-checker suppression
comment is refused while the same file without it passes.

The test builds a throwaway git repo in tmp_path, writes a config yaml outside
the tree containing the committed repo block for the hook, and runs
``pre-commit run --config <config>`` to verify both the clean and the
suppression-growth cases.

test_file_outside_canonical_locations_fails uses the same throwaway tree for a
staged new code file outside the canonical locations and expects the hook to
refuse it, naming the file. test_hook_matches_ci_job checks the committed hook
block against its CI twin, the canonical-file-shape job in
.github/workflows/ci.yml: the job's CANONICAL_FILE_SHAPE_CORE env pins the
same omnibase_core rev, the hook args are --rules file-shape, the job's run
text invokes the ratchet with the same rules flag, and the hook carries no
stages key of its own.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"

HOOK_ID = "canonical-file-shape"
PLANTED = "tests/test_planted.py"
CLEAN_BODY = "def test_example() -> None:\n    pass\n"

# Build the suppression comment by string concatenation so this module source
# never contains the literal suppression comment.
_SUPPRESSION = "# type:" + " ignore"


def _committed_hook_block() -> dict[str, Any]:
    """Return the committed repo block that contains the canonical-file-shape hook."""
    config = yaml.safe_load(PRE_COMMIT_CONFIG.read_text())
    blocks = [
        repo
        for repo in config["repos"]
        if any(hook["id"] == HOOK_ID for hook in repo["hooks"])
    ]
    assert len(blocks) == 1, f"exactly one repo block must contain hook id {HOOK_ID!r}"
    return blocks[0]


def _committed_default_stages() -> list[str]:
    """Return the default_stages from the committed config."""
    config = yaml.safe_load(PRE_COMMIT_CONFIG.read_text())
    stages: list[str] = config["default_stages"]
    return stages


def _git(tree: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=tree,
        check=True,
        env=scrub_git_location_env(os.environ),
    )


def _build_tree(tmp_path: Path) -> Path:
    """Create a throwaway git repo with one initial commit."""
    tree = tmp_path / "repo"
    tree.mkdir()
    _git(tree, "init", "-q")
    _git(tree, "config", "user.email", "test@example.com")
    _git(tree, "config", "user.name", "Test")

    baseline_dir = tree / ".onex_ratchets"
    baseline_dir.mkdir()
    baseline_file = baseline_dir / "canonical_file_shape_baseline.txt"
    baseline_file.write_text("# canonical-file-shape baseline\n")

    _git(tree, "add", ".")
    _git(tree, "commit", "-q", "-m", "initial")
    return tree


def _write_config(tmp_path: Path, tree: Path) -> Path:
    """Write a config yaml outside the tree with the committed hook block."""
    config_data: dict[str, Any] = {
        "repos": [_committed_hook_block()],
        "default_stages": _committed_default_stages(),
    }

    config_path = tmp_path / "test_config.yaml"
    config_path.write_text(yaml.dump(config_data, default_flow_style=False))
    return config_path


def _run_hook(tree: Path, config_path: Path) -> subprocess.CompletedProcess[str]:
    """Run pre-commit with the test config on the throwaway tree."""
    return subprocess.run(
        [sys.executable, "-m", "pre_commit", "run", "--config", str(config_path)],
        cwd=tree,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )


def _stage_planted(tree: Path, body: str) -> None:
    (tree / "tests").mkdir()
    (tree / PLANTED).write_text(body)
    _git(tree, "add", PLANTED)


def test_clean_file_passes(tmp_path: Path) -> None:
    """A staged file without a suppression comment passes the hook."""
    tree = _build_tree(tmp_path)
    config_path = _write_config(tmp_path, tree)

    _stage_planted(tree, CLEAN_BODY)

    result = _run_hook(tree, config_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Passed" in result.stdout


def test_suppression_comment_fails(tmp_path: Path) -> None:
    """A staged file that adds a new type-checker suppression comment is refused."""
    tree = _build_tree(tmp_path)
    config_path = _write_config(tmp_path, tree)

    _stage_planted(tree, CLEAN_BODY + f"    {_SUPPRESSION}\n")

    result = _run_hook(tree, config_path)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "suppression-growth" in result.stdout


def test_file_outside_canonical_locations_fails(tmp_path: Path) -> None:
    """A staged new code file outside the canonical locations is refused by name."""
    tree = _build_tree(tmp_path)
    config_path = _write_config(tmp_path, tree)

    scripts_dir = tree / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "new_tool.py").write_text(CLEAN_BODY)
    _git(tree, "add", "scripts/new_tool.py")

    result = _run_hook(tree, config_path)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "scripts/new_tool.py" in result.stdout + result.stderr


def test_hook_matches_ci_job() -> None:
    """The committed hook block pins the same rev and rules as its CI job."""
    hook_block = _committed_hook_block()
    hooks = [hook for hook in hook_block["hooks"] if hook["id"] == HOOK_ID]
    assert len(hooks) == 1, f"exactly one hook must have id {HOOK_ID!r}"
    hook = hooks[0]

    workflow_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    workflow = yaml.safe_load(workflow_path.read_text())
    job = workflow["jobs"]["canonical-file-shape"]

    core_env = job["env"]["CANONICAL_FILE_SHAPE_CORE"]
    assert core_env.endswith("@" + hook_block["rev"])

    assert hook["args"] == ["--rules", "file-shape"]
    assert "stages" not in hook

    run_text = "\n".join(step.get("run", "") for step in job["steps"])
    assert "--rules file-shape" in run_text
