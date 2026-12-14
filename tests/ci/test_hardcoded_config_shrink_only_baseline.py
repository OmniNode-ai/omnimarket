# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hard-coded configuration check refuses growth and allows shrinkage (OMN-24052).

Operator RULING 2026-12-06T16:52:10Z, enforced by RULING 2026-12-11T22:33:08Z:
omnimarket runs the hard-coded configuration check the other repositories run,
against a shrink-only baseline. The negative control adds one new hard-coded
entry to a throwaway repository and expects the check to refuse it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MODULE = (
    "omnibase_core.validation.hardcoded_model_config.runtime_hardcoded_model_config"
)
BASELINE = "config/hardcoded_model_config_baseline.yaml"
CLEAN = "x = 1\n"
# Assembled so this file's own source carries no hard-coded host for the check to find.
_HOST = "http://10.0." + "0.5"
HARDCODED = f'x = 1\nENDPOINT = "{_HOST}:8000/v1"\n'

pytestmark = pytest.mark.unit


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=repo,
        env=_env(),
        check=True,
        capture_output=True,
    )


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", MODULE, *args],
        cwd=repo,
        env=_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def _write_baseline(repo: Path) -> None:
    result = _run(repo, "--all", "--baseline", BASELINE, "--write-baseline")
    assert result.returncode == 0, result.stdout + result.stderr


def _entries(repo: Path) -> int:
    loaded = yaml.safe_load((repo / BASELINE).read_text(encoding="utf-8"))
    return len(loaded["entries"])


def _repo(tmp_path: Path, source: str, *, baselined: bool) -> Path:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "config").mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    (repo / "src" / "a.py").write_text(source, encoding="utf-8")
    (repo / BASELINE).write_text("schema_version: 1\nentries: []\n", encoding="utf-8")
    _git(repo, "add", "-A")
    if baselined:
        _write_baseline(repo)
        _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def test_clean_tree_passes(tmp_path: Path) -> None:
    repo = _repo(tmp_path, CLEAN, baselined=False)
    result = _run(repo, "--all", "--baseline", BASELINE)
    assert result.returncode == 0, result.stdout + result.stderr


def test_new_hardcoded_entry_is_refused(tmp_path: Path) -> None:
    """Negative control: one new hard-coded entry is refused."""
    repo = _repo(tmp_path, CLEAN, baselined=False)
    (repo / "src" / "a.py").write_text(HARDCODED, encoding="utf-8")
    _git(repo, "add", "-A")
    result = _run(repo, "--all", "--baseline", BASELINE)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 new finding(s)" in result.stdout + result.stderr


def test_baselined_entry_passes(tmp_path: Path) -> None:
    repo = _repo(tmp_path, HARDCODED, baselined=True)
    assert _entries(repo) == 1
    result = _run(repo, "--all", "--baseline", BASELINE, "--base", "HEAD")
    assert result.returncode == 0, result.stdout + result.stderr


def test_baseline_growth_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path, CLEAN, baselined=False)
    (repo / "src" / "a.py").write_text(HARDCODED, encoding="utf-8")
    _git(repo, "add", "-A")
    _write_baseline(repo)
    _git(repo, "add", "-A")
    assert _entries(repo) == 1
    result = _run(repo, "--all", "--baseline", BASELINE, "--base", "HEAD")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 added baseline" in result.stdout + result.stderr


def test_baseline_removal_passes(tmp_path: Path) -> None:
    repo = _repo(tmp_path, HARDCODED, baselined=True)
    (repo / "src" / "a.py").write_text(CLEAN, encoding="utf-8")
    _git(repo, "add", "-A")
    stale = _run(repo, "--all", "--baseline", BASELINE, "--base", "HEAD")
    assert stale.returncode == 1, stale.stdout + stale.stderr
    _write_baseline(repo)
    _git(repo, "add", "-A")
    assert _entries(repo) == 0
    result = _run(repo, "--all", "--baseline", BASELINE, "--base", "HEAD")
    assert result.returncode == 0, result.stdout + result.stderr


def test_ci_pin_equals_precommit_rev() -> None:
    workflow = (ROOT / ".github/workflows/hardcoded-model-config.yml").read_text()
    pin = re.search(r"core_ref:\s*([0-9a-f]{40})", workflow)
    assert pin is not None
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = {
        hook["id"]: repo["rev"]
        for repo in config["repos"]
        for hook in repo["hooks"]
        if repo["repo"].endswith("/omnibase_core")
    }
    assert hooks["check-hardcoded-model-config-compute"] == pin.group(1)


def test_check_is_a_required_context_with_a_producer() -> None:
    context = "hardcoded-model-config / hardcoded-model-config"
    gate = (ROOT / "scripts/ci/ci_summary_gate.py").read_text()
    producers = (ROOT / "scripts/ci/ci_summary_external_producers.json").read_text()
    shim = (ROOT / ".github/workflows/merge-group-pr-scoped-contexts.yml").read_text()
    assert f'"{context}",' in gate
    assert f'"{context}": {{' in producers
    assert f'name: "{context}"' in shim
