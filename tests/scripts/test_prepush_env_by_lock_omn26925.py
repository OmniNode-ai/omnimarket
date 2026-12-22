# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pre-push environment per uv.lock and interpreter, usable by the v1 hook (OMN-26925)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts.hooks import install_prepush_hook as installer
from tests.scripts.test_prepush_snapshot_provenance import (
    _commit,
    _fixture_repo,
    _git,
)

pytestmark = pytest.mark.unit


def _two_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, ...]:
    repo, _caller = _fixture_repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setenv("PREPUSH_SNAPSHOT_CACHE_ROOT", str(cache))
    first = installer.prepare(cwd=repo, local_sha=_git(repo, "rev-parse", "HEAD"))
    (repo / "src" / "targetpkg" / "__init__.py").write_text(
        "PROVENANCE = 'second-commit'\n", encoding="utf-8"
    )
    second = installer.prepare(cwd=repo, local_sha=_commit(repo, "second"))
    return repo, cache, first, second


def _imported(entry: Path) -> str:
    """Import the project the way the installed v1 hook runs the prepared env."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run(
        [
            str(entry / "venv" / "bin" / "python"),
            "-c",
            "import targetpkg; print(targetpkg.PROVENANCE)",
        ],
        cwd=entry.parent,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_two_commits_with_one_lock_share_one_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo, _cache, first, second = _two_commits(tmp_path, monkeypatch)

    assert (first / "venv").resolve() == (second / "venv").resolve()
    assert _imported(first) == "committed-target"
    assert _imported(second) == "second-commit"
    for entry in (first, second):
        manifest = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["policy"] == "uv-sync-frozen-offline-no-editable-v1"


def test_uv_run_in_the_entry_environment_imports_that_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _cache, first, _second = _two_commits(tmp_path, monkeypatch)
    result = subprocess.run(
        [
            "uv",
            "run",
            "--frozen",
            "python",
            "-c",
            "import targetpkg; print(targetpkg.PROVENANCE)",
        ],
        cwd=repo,
        env={
            **os.environ,
            "UV_PROJECT_ENVIRONMENT": str(first / "venv"),
            "UV_NO_SYNC": "1",
            "UV_OFFLINE": "1",
        },
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "committed-target"


def test_the_installed_hook_runs_a_shared_environment_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, cache, _first, second = _two_commits(tmp_path, monkeypatch)
    sha = _git(repo, "rev-parse", "HEAD")
    hook = installer.install(cwd=repo)
    record = tmp_path / "record.txt"

    result = subprocess.run(
        [str(hook), "origin", "unused"],
        cwd=repo,
        input=f"refs/heads/topic {sha} refs/heads/topic {'0' * 40}\n",
        env={
            **os.environ,
            "PREPUSH_SNAPSHOT_CACHE_ROOT": str(cache),
            "PREPUSH_RECORD": str(record),
            "UV_OFFLINE": "1",
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    provenance, path = record.read_text(encoding="utf-8").strip().split("|", 1)
    assert provenance == "second-commit"
    assert path.startswith(str(second / "site"))


def test_prune_removes_only_environments_no_entry_links_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_prepush_snapshot_prune_effect import prune_cache

    repo, cache, first, second = _two_commits(tmp_path, monkeypatch)
    orphan = cache / "envs" / "orphan"
    orphan.mkdir()

    prune_cache(cache_root=cache, keep_entry=second, root=repo)

    assert not orphan.exists()
    assert (first / "venv" / "bin" / "python").is_file()
