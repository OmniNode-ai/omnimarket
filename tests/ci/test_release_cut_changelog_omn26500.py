# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a CHANGELOG.md the release cut added is removed by the post-release bump."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.models.model_github_gateway_io import ModelCommitCheckRunsResult
from scripts.ci.post_release_dev_bump import (
    remove_cut_changelog,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LINT_RECORDING = (
    _REPO_ROOT
    / "tests"
    / "fixtures"
    / "omn26500"
    / "lint_read_rebuilt_release_head.json"
)

pytestmark = pytest.mark.unit


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=cut",
            "-c",
            "user.email=cut@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            "-C",
            str(root),
            *args,
        ],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _commit(root: Path, message: str, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "dev")
    _commit(root, "dev", {"pyproject.toml": "[project]\nversion = '0.4.324'\n"})
    return root


def test_a_cut_that_adds_the_changelog_is_recognised(repo: Path) -> None:
    _commit(repo, "chore: release", {"CHANGELOG.md": "## v0.4.324\n"})
    _git(repo, "tag", "v0.4.324")

    assert remove_cut_changelog(repo, "0.4.324", apply=False) is True


def test_a_cut_that_only_edits_an_existing_changelog_is_not(repo: Path) -> None:
    _commit(repo, "earlier notes", {"CHANGELOG.md": "## v0.4.323\n"})
    _commit(repo, "chore: release", {"CHANGELOG.md": "## v0.4.324\n## v0.4.323\n"})
    _git(repo, "tag", "v0.4.324")

    assert remove_cut_changelog(repo, "0.4.324", apply=True) is False
    assert (repo / "CHANGELOG.md").is_file()


def test_an_unknown_tag_removes_nothing(repo: Path) -> None:
    _commit(repo, "chore: release", {"CHANGELOG.md": "## v0.4.324\n"})

    assert remove_cut_changelog(repo, "9.9.9", apply=True) is False
    assert (repo / "CHANGELOG.md").is_file()


def test_the_first_commit_of_a_repository_has_no_parent_to_add_over(
    repo: Path,
) -> None:
    _git(repo, "tag", "v0.0.1")
    (repo / "CHANGELOG.md").write_text("## notes\n")

    assert remove_cut_changelog(repo, "0.0.1", apply=True) is False
    assert (repo / "CHANGELOG.md").is_file()


def test_without_apply_the_file_is_reported_and_kept(repo: Path) -> None:
    _commit(repo, "chore: release", {"CHANGELOG.md": "## v0.4.324\n"})
    _git(repo, "tag", "v0.4.324")

    assert remove_cut_changelog(repo, "0.4.324", apply=False) is True
    assert (repo / "CHANGELOG.md").is_file()
    assert remove_cut_changelog(repo, "0.4.324", apply=True) is True
    assert not (repo / "CHANGELOG.md").exists()
    assert remove_cut_changelog(repo, "0.4.324", apply=True) is False


def test_a_changelog_the_squash_landing_added_under_the_release_heading_is_recognised(
    repo: Path,
) -> None:
    """The tag commit carries no CHANGELOG.md; the release PR's squash on dev adds it."""
    _commit(repo, "chore(release): release v0.4.330", {"pyproject.toml": "v\n"})
    _git(repo, "tag", "v0.4.330")
    _commit(
        repo,
        "chore: release 0.4.330 (squash)",
        {"CHANGELOG.md": "## v0.4.330 (2026-11-28)\n\n### Release\n"},
    )

    assert remove_cut_changelog(repo, "0.4.330", apply=True) is True
    assert not (repo / "CHANGELOG.md").exists()


def test_a_changelog_under_another_release_heading_stays_when_the_tag_lacks_it(
    repo: Path,
) -> None:
    _commit(repo, "chore(release): release v0.4.330", {"pyproject.toml": "v\n"})
    _git(repo, "tag", "v0.4.330")
    _commit(repo, "notes", {"CHANGELOG.md": "## v0.4.299\n"})

    assert remove_cut_changelog(repo, "0.4.330", apply=True) is False
    assert (repo / "CHANGELOG.md").is_file()


def _recording() -> dict[str, Any]:
    return json.loads(_LINT_RECORDING.read_text(encoding="utf-8"))


def _done_gate_command() -> str:
    contract = yaml.safe_load(
        (_REPO_ROOT / "contracts" / "OMN-26500.yaml").read_text(encoding="utf-8")
    )
    return next(
        item["checks"][0]["check_value"]
        for item in contract["dod_evidence"]
        if item["id"] == "dod-omn26500-ac3-lint-success"
    )


def _done_gate_exit_status(recording: dict[str, Any], workdir: Path) -> int:
    bin_dir = workdir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (workdir / "recording.json").write_text(json.dumps(recording), encoding="utf-8")
    stub = bin_dir / "onex"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "recording = json.loads(open('recording.json', encoding='utf-8').read())\n"
        "if sys.argv[1:] == recording['lint_read']['argv']:\n"
        "    print(json.dumps({'result': recording['lint_read']['result']}))\n"
        "else:\n"
        "    print(json.dumps({'result': {'check_runs': []}}))\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    done = subprocess.run(
        ["sh", "-c", _done_gate_command()],
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        cwd=workdir,
    )
    return done.returncode


def test_done_gate_lint_check_passes_against_the_recorded_read(tmp_path: Path) -> None:
    assert _done_gate_exit_status(_recording(), tmp_path) == 0


@pytest.mark.parametrize(
    "runs",
    [
        pytest.param([("completed", "failure")], id="failure"),
        pytest.param([("in_progress", None)], id="in-progress"),
        pytest.param(
            [("completed", "success"), ("completed", "failure")], id="one-of-two-failed"
        ),
        pytest.param([], id="no-runs"),
    ],
)
def test_done_gate_lint_check_fails_when_the_recorded_run_did_not_succeed(
    runs: list[tuple[str, str | None]], tmp_path: Path
) -> None:
    recording = copy.deepcopy(_recording())
    recording["lint_read"]["result"]["check_runs"] = [
        {"status": status, "conclusion": conclusion} for status, conclusion in runs
    ]
    assert _done_gate_exit_status(recording, tmp_path) != 0


def test_done_gate_lint_check_recorded_read_is_of_the_rebuilt_release_head() -> None:
    recording = _recording()
    read = ModelCommitCheckRunsResult.model_validate(recording["lint_read"]["result"])
    release = recording["release_pr_read"]["result"]
    assert release["merged"] is True
    assert release["title"].startswith("chore: release omnimarket 0.4.325")
    assert read.repo == release["repo"]
    assert read.head_sha == release["head_sha"]
    assert read.check_name == "lint"
    assert read.check_runs
    committed_at = datetime.fromisoformat(recording["train_change"]["committed_at"])
    for run in read.check_runs:
        assert run.name == "lint"
        assert run.status == "completed"
        assert run.conclusion == "success"
        assert run.started_at is not None
        assert datetime.fromisoformat(run.started_at) > committed_at
