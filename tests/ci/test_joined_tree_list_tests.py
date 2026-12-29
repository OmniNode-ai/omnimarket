# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list tests run on the head joined with the base branch as it is now, and a red one stops the merge (OMN-28718).

A list test reads a committed list against the tree. Two changes can each pass one alone and fail it together. The
shell lines of the job are read out of ``.github/workflows/ci.yml`` and run in a small repository where that happens:
the base branch gains a list test after the pull request's head was made, and the head adds a file the list lacks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from scripts.ci.ci_summary_gate import (
    EXIT_FAILURE,
    EXIT_SUCCESS,
    GATE_JOBS,
    STRICT_GATE_JOBS,
    evaluate,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_JOB_ID = "joined-tree-list-tests"
_JOB_NAME = "Joined Tree List Tests"
_JOIN_STEP = "Join the head with the base branch as it is now"
_RUN_STEP = "List tests on the joined tree"
_PLANTED_TEST = "tests/test_planted_list.py"
_PLANTED_TEST_SOURCE = """\
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_item_is_listed() -> None:
    listed = set((ROOT / "items.txt").read_text().split())
    assert {p.name for p in (ROOT / "items").iterdir()} - listed == set()
"""


def _workflow() -> dict[str, Any]:
    loaded = yaml.safe_load(
        (_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert isinstance(loaded, dict)
    return loaded


def _job() -> dict[str, Any]:
    job: dict[str, Any] = _workflow()["jobs"][_JOB_ID]
    return job


def _step(name: str) -> dict[str, Any]:
    found = [s for s in _job()["steps"] if s.get("name") == name]
    assert len(found) == 1, f"expected one step named {name!r}"
    step: dict[str, Any] = found[0]
    return step


def _env(extra: Mapping[str, str]) -> dict[str, str]:
    return {**scrub_git_location_env(os.environ), **extra}


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            f"core.hooksPath={os.devnull}",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return completed.stdout.strip()


def _commit(root: Path, files: Mapping[str, str], message: str) -> str:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


@dataclass(frozen=True)
class _PullRequest:
    """A clone of the pull request's head, whose origin moved its base branch after the clone was made."""

    clone: Path
    head: str


def _pull_request(
    tmp_path: Path, head_files: Mapping[str, str], base_files: Mapping[str, str]
) -> _PullRequest:
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "dev")
    _commit(origin, {"items/a": "a\n", "items.txt": "a\n"}, "base")
    _git(origin, "checkout", "-q", "-b", "change")
    head = _commit(origin, head_files, "head")
    _git(origin, "checkout", "-q", "dev")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--branch", "change", str(origin), str(clone))
    _commit(origin, base_files, "merged into the base after the head was checked out")
    return _PullRequest(clone, head)


def _run_step(
    name: str, clone: Path, extra: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run a step's script as the runner does, with ``uv run pytest`` answered by this interpreter."""
    script = _step(name)["run"].replace(
        "uv run pytest", f'"{sys.executable}" -m pytest'
    )
    bash = shutil.which("bash")
    assert bash is not None
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=clone,
        capture_output=True,
        text=True,
        check=False,
        env=_env(extra),
    )


def _join(pr: _PullRequest) -> subprocess.CompletedProcess[str]:
    return _run_step(_JOIN_STEP, pr.clone, {"BASE_REF": "dev", "HEAD_SHA": pr.head})


def _list_tests(pr: _PullRequest) -> subprocess.CompletedProcess[str]:
    return _run_step(
        _RUN_STEP,
        pr.clone,
        {"LIST_TESTS": _PLANTED_TEST, "PYTEST_ADDOPTS": "-p no:cacheprovider"},
    )


def test_a_planted_list_clash_is_red_on_the_joined_tree_only(tmp_path: Path) -> None:
    pr = _pull_request(
        tmp_path,
        head_files={"items/b": "b\n"},
        base_files={_PLANTED_TEST: _PLANTED_TEST_SOURCE},
    )
    assert not (pr.clone / _PLANTED_TEST).exists(), "alone, the head has no list test"
    joined = _join(pr)
    assert joined.returncode == 0, joined.stderr
    result = _list_tests(pr)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "test_every_item_is_listed" in result.stdout


def test_a_joined_tree_without_a_clash_passes(tmp_path: Path) -> None:
    pr = _pull_request(
        tmp_path,
        head_files={"items/b": "b\n", "items.txt": "a\nb\n"},
        base_files={_PLANTED_TEST: _PLANTED_TEST_SOURCE},
    )
    joined = _join(pr)
    assert joined.returncode == 0, joined.stderr
    result = _list_tests(pr)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_head_that_does_not_join_is_red(tmp_path: Path) -> None:
    pr = _pull_request(
        tmp_path,
        head_files={"items.txt": "a\nhead\n"},
        base_files={"items.txt": "a\nbase\n"},
    )
    assert _join(pr).returncode != 0


def test_the_job_runs_for_a_pull_request_after_the_long_jobs() -> None:
    """It waits for the suite and the lint, so the base it joins is read near the end of the run."""
    job = _job()
    assert job["name"] == _JOB_NAME
    assert {"lint", "test"} <= set(job["needs"])
    assert "!github.event.pull_request.draft" in job["if"]
    assert "continue-on-error" not in job
    for name in (_JOIN_STEP, _RUN_STEP):
        step = _step(name)
        assert step["if"] == "github.event_name == 'pull_request'"
        assert "continue-on-error" not in step
    env = _step(_JOIN_STEP)["env"]
    assert env["BASE_REF"] == "${{ github.base_ref }}"
    assert env["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"


def test_every_listed_list_test_is_in_the_tree() -> None:
    listed = _job()["env"]["LIST_TESTS"].split()
    assert "tests/ci/test_code_written_limit_list.py" in listed
    assert [p for p in listed if not (_ROOT / p).is_file()] == []
    assert len(listed) == len(set(listed))


def test_a_red_joined_run_turns_ci_summary_red() -> None:
    assert _JOB_NAME in STRICT_GATE_JOBS
    rows: list[dict[str, object]] = [
        {"name": gate, "status": "completed", "conclusion": "success"}
        for gate in (*GATE_JOBS, "Tests (Split 1/1)")
    ]
    code, report = evaluate(rows)
    assert code == EXIT_SUCCESS, report
    for conclusion in ("failure", "skipped"):
        for row in rows:
            if row["name"] == _JOB_NAME:
                row["conclusion"] = conclusion
        code, report = evaluate(rows)
        assert code == EXIT_FAILURE, report
        assert _JOB_NAME in report
