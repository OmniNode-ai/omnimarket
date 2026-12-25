# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998 -- the bare cache the runner makes carries the repository's ``origin``.

A worktree shares its bare cache's config, so a cache made by ``git init --bare``
plus a fetch by URL left every lane worktree with no ``origin`` and a lane's push
died with "'origin' does not appear to be a git repository". The runner adds
``origin`` when the cache has none (also repairing an existing cache) and never
rewrites one that is set: the same rule as the ssh lab-run path.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_lab_work_unit_effect import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


@pytest.fixture
def world(tmp_path: Path) -> tuple[Path, str]:
    origin = tmp_path / "origin" / "OmniNode-ai" / "demo"
    origin.mkdir(parents=True)
    _git("init", "-q", cwd=origin)
    (origin / "base.py").write_text("BASE = 1\n")
    _git("add", "base.py", cwd=origin)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x", cwd=origin)
    (origin.parent / "demo.git").symlink_to(origin / ".git")
    return tmp_path, _git("rev-parse", "HEAD", cwd=origin)


def _run_origin_probe(root: Path, sha: str) -> tuple[EnumLabWorkUnitStatus, str]:
    request = ModelLabWorkUnitRequest.model_validate(
        {
            "work_unit_id": "lw-origin-0001",
            "target_host": "h053",
            "repo": "OmniNode-ai/demo",
            "commit_sha": sha,
            "argv": ["git", "remote", "get-url", "origin"],
            "timeout_seconds": 60,
            "lane": "test-lane",
        }
    )
    runner = LocalShellLabWorkExecutor(
        root / "work", url_base=f"file://{root / 'origin'}"
    )
    receipt = runner.run(request, "h053")
    return receipt.status, receipt.output_tail.strip()


def test_a_fresh_cache_gives_the_lane_worktree_the_repository_origin(
    world: tuple[Path, str],
) -> None:
    root, sha = world
    status, tail = _run_origin_probe(root, sha)
    assert status is EnumLabWorkUnitStatus.COMPLETED, tail
    assert tail == f"file://{root / 'origin'}/OmniNode-ai/demo.git"


def test_an_existing_cache_with_no_origin_is_repaired(
    world: tuple[Path, str],
) -> None:
    root, sha = world
    bare = root / "work" / "repos" / "demo.git"
    bare.parent.mkdir(parents=True)
    _git("init", "--bare", "-q", str(bare), cwd=root)
    with pytest.raises(subprocess.CalledProcessError):
        _git("-C", str(bare), "remote", "get-url", "origin", cwd=root)
    status, tail = _run_origin_probe(root, sha)
    assert status is EnumLabWorkUnitStatus.COMPLETED, tail
    assert tail.endswith("/OmniNode-ai/demo.git")


def test_an_origin_already_set_is_left_as_it_is(world: tuple[Path, str]) -> None:
    root, sha = world
    bare = root / "work" / "repos" / "demo.git"
    bare.parent.mkdir(parents=True)
    _git("init", "--bare", "-q", str(bare), cwd=root)
    _git("remote", "add", "origin", "https://example.invalid/kept.git", cwd=bare)
    status, tail = _run_origin_probe(root, sha)
    assert status is EnumLabWorkUnitStatus.COMPLETED, tail
    assert tail == "https://example.invalid/kept.git"
