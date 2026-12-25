# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared clone with a tracked file edited in place is still brought to origin (OMN-26966).

The host script runs against real git repositories: an origin, the clone a host declares, and a second
checkout that moves origin on. The dirty edit is backed up as a patch first, then put back when it applies
to the new head and left in the backup alone when it does not.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.clone_fast_forward_script import HOST_SCRIPT

pytestmark = pytest.mark.unit


def _git(cwd: Path, *argv: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *argv,
        ],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _commit(repo: Path, rel: str, text: str, message: str) -> None:
    (repo / rel).write_text(text, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", message)
    _git(repo, "push", "-q", "origin", "main")


def _layout(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(origin)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    mover = tmp_path / "mover"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(mover)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    _git(mover, "checkout", "-q", "-b", "main")
    body = "".join(f"line {i}\n" for i in range(30))
    _commit(mover, "overlay.yaml", body, "base")
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(clone)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return mover, clone


def _run(clone: Path, home: Path, *extra: str) -> dict[str, str]:
    env = scrub_git_location_env(os.environ)
    env["HOME"] = str(home)
    done = subprocess.run(
        ["sh", "-c", HOST_SCRIPT, "sh", str(clone), "main", *extra],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)


def test_dirty_edit_that_applies_is_kept_on_the_new_head(tmp_path: Path) -> None:
    mover, clone = _layout(tmp_path)
    lines = (clone / "overlay.yaml").read_text(encoding="utf-8").splitlines()
    lines[29] = "ticket_roots: [OMN]"
    (clone / "overlay.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    moved = "added at the top\n" + "".join(f"line {i}\n" for i in range(30))
    _commit(mover, "overlay.yaml", moved, "upstream")

    got = _run(clone, tmp_path / "home", "reapply")

    assert got["STATE"] == "READ"
    assert got["AFTER"] == got["ORIGIN"]
    text = (clone / "overlay.yaml").read_text(encoding="utf-8")
    assert "added at the top" in text
    assert "ticket_roots: [OMN]" in text
    backups = list((tmp_path / "home").rglob("dirty.patch"))
    assert len(backups) == 1
    assert "ticket_roots: [OMN]" in backups[0].read_text(encoding="utf-8")


def test_dirty_edit_that_conflicts_is_backed_up_and_the_clone_reaches_origin(
    tmp_path: Path,
) -> None:
    mover, clone = _layout(tmp_path)
    lines = (clone / "overlay.yaml").read_text(encoding="utf-8").splitlines()
    lines[5] = "local edit"
    (clone / "overlay.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    lines[5] = "upstream edit"
    _commit(mover, "overlay.yaml", "\n".join(lines) + "\n", "upstream")

    got = _run(clone, tmp_path / "home", "reapply")

    assert got["AFTER"] == got["ORIGIN"]
    assert "upstream edit" in (clone / "overlay.yaml").read_text(encoding="utf-8")
    assert _git(clone, "status", "--porcelain", "--untracked-files=no") == ""
    patch = next((tmp_path / "home").rglob("dirty.patch"))
    assert "local edit" in patch.read_text(encoding="utf-8")
    assert str(patch.parent) in got["MESSAGE"]


def test_clean_clone_writes_no_backup(tmp_path: Path) -> None:
    mover, clone = _layout(tmp_path)
    _commit(mover, "overlay.yaml", "changed\n", "upstream")

    got = _run(clone, tmp_path / "home")

    assert got["AFTER"] == got["ORIGIN"]
    assert not list((tmp_path / "home").rglob("dirty.patch"))


def test_without_reapply_the_clone_is_left_clean_and_the_edit_is_in_the_backup(
    tmp_path: Path,
) -> None:
    mover, clone = _layout(tmp_path)
    lines = (clone / "overlay.yaml").read_text(encoding="utf-8").splitlines()
    lines[29] = "ticket_roots: [OMN]"
    (clone / "overlay.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _commit(mover, "overlay.yaml", "changed\n", "upstream")

    got = _run(clone, tmp_path / "home")

    assert got["AFTER"] == got["ORIGIN"]
    assert _git(clone, "status", "--porcelain", "--untracked-files=no") == ""
    patch = next((tmp_path / "home").rglob("dirty.patch"))
    assert "ticket_roots: [OMN]" in patch.read_text(encoding="utf-8")
