# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A planted model choice turns an omnimarket pull request red (OMN-26651, AC2).

The chain has three links and each is asserted: the guard command the ci.yml job runs
exits 1 over a tree that gains one model literal in ``src`` and 0 over the same tree
without it; the ci.yml job that runs that command carries no ``if`` and no ``needs``;
and the job is a strict row of the CI Summary table, so a red job is a red CI Summary.
The first link runs the real guard over a scratch git tree against an empty baseline,
the way the job runs it over this tree.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validation.hardcoded_model_config import (
    runtime_hardcoded_model_config as runtime,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
RULES = REPO_ROOT / "scripts" / "ci" / "ci_summary_rules.json"
JOB_KEY = "hardcoded-model-config"
STRICT_ROW = "hardcoded-model-config / hardcoded-model-config"

# The planted model choice is read from the fixture the guard does not scan (the fixture
# exists to hold the choices the guard must refuse), so this file holds no model literal.
PLANTED = yaml.safe_load(
    (
        Path(__file__).parent / "fixtures" / "omn26651" / "planted_forms.fixture"
    ).read_text(encoding="utf-8")
)["bare model id"]
PLANTED_PATH = PLANTED["path"]
PLANTED_TEXT = PLANTED["text"]
CLEAN_TEXT = "VALUE = 1\n"
_GIT_LOCATION_ENV = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}
)


def scrub_git_location_env(env: dict[str, str]) -> dict[str, str]:
    """Drop the git location variables before shelling out to git (OMN-14891)."""
    return {k: v for k, v in env.items() if k not in _GIT_LOCATION_ENV}


def _git(root: Path, *argv: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *argv],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(dict(os.environ)),
    )


def _scratch_tree(root: Path, text: str) -> None:
    _git(root, "init", "-q")
    target = root / PLANTED_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    (root / "baseline.yaml").write_text(
        "schema_version: 1\nentries: []\n", encoding="utf-8"
    )
    _git(root, "add", "-A")


def _guard(root: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.chdir(root)
    return runtime.main(["--all", "--baseline", "baseline.yaml"])


def test_the_guard_exits_red_on_a_planted_model_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scratch_tree(tmp_path, PLANTED_TEXT)
    assert _guard(tmp_path, monkeypatch) == 1


def test_the_guard_exits_green_without_the_planted_model_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scratch_tree(tmp_path, CLEAN_TEXT)
    assert _guard(tmp_path, monkeypatch) == 0


def test_the_ci_job_that_runs_the_guard_cannot_be_skipped() -> None:
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][JOB_KEY]
    assert job["uses"] == "./.github/workflows/hardcoded-model-config-reusable.yml"
    assert job.get("if") in (None, "${{ !github.event.pull_request.draft }}")
    assert "needs" not in job


def test_the_job_is_a_strict_row_of_ci_summary() -> None:
    doc = json.loads(RULES.read_text(encoding="utf-8"))
    names = [e["name"] for e in doc["rules"]["STRICT_GATE_JOBS"]["entries"]]
    assert STRICT_ROW in names
