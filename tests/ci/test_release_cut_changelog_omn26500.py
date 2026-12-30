# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a CHANGELOG.md the release cut added is removed by the post-release bump."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from scripts.ci.post_release_dev_bump import (
    remove_cut_changelog,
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


def test_done_gate_lint_check_reads_a_fixed_head_and_requires_success() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[2] / "contracts" / "OMN-26500.yaml"
        ).read_text(encoding="utf-8")
    )
    command = next(
        item["checks"][0]["check_value"]
        for item in contract["dod_evidence"]
        if item["id"] == "dod-omn26500-ac3-lint-success"
    )
    words = shlex.split(command)
    head = words[words.index("--head-sha") + 1]
    assert len(head) == 40
    assert set(head) <= set("0123456789abcdef")
    program = words[words.index("jq") + 2]

    def passes(runs: list[tuple[str, str | None]]) -> bool:
        answer = {
            "result": {"check_runs": [{"status": s, "conclusion": c} for s, c in runs]}
        }
        done = subprocess.run(
            ["jq", "-e", program],
            input=json.dumps(answer),
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode == 0

    assert passes([("completed", "success")])
    assert not passes([("completed", "failure")])
    assert not passes([("in_progress", None)])
    assert not passes([("completed", "success"), ("completed", "failure")])
    assert not passes([])
