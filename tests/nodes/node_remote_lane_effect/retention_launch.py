# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run folder as the launcher leaves it, on a scripted host.

The run folder is a linked worktree of an owner clone, the context folder holds the
files a start writes in their order, and the receipt says what that start said.
The user manager is a script and the process table is empty, so a check never
depends on the machine it runs on.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from .run_folder_world import _PREAMBLE

_IDENT = {
    "GIT_AUTHOR_NAME": "Check",
    "GIT_AUTHOR_EMAIL": "check@example.com",
    "GIT_COMMITTER_NAME": "Check",
    "GIT_COMMITTER_EMAIL": "check@example.com",
}


def _git(where: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(where), *args],
        env={**scrub_git_location_env(os.environ), **_IDENT},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout


def script_host(monkeypatch: pytest.MonkeyPatch, base: Path) -> None:
    """An answering user manager, an empty process table and a registry root."""
    scripts = base / "host-bin"
    scripts.mkdir()
    manager = scripts / "systemctl"
    manager.write_text(
        "#!/bin/sh\necho LoadState=not-found\necho ActiveState=inactive\n"
        "echo ControlGroup=\n"
    )
    manager.chmod(0o755)
    (base / "registry").mkdir()
    monkeypatch.setenv("PATH", f"{scripts}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("OMNI_HOME", str(base / "registry"))
    monkeypatch.setenv("RUN_FOLDER_VIEW", uuid.uuid4().hex)
    listdir = os.listdir
    monkeypatch.setattr(
        os,
        "listdir",
        lambda path=".": [] if str(path) == "/proc" else listdir(path),
    )


def quiet_program(program: str) -> str:
    """The shipped program, seeing only the processes of this check."""
    marker = "\nrequest = json.loads("
    assert program.count(marker) == 1, "the program's request line moved"
    return program.replace(marker, _PREAMBLE + marker)


def _owner(base: Path) -> Path:
    owner = base / "registry" / "widgets"
    if owner.exists():
        return owner
    seed, origin = base / "launch-seed", base / "launch-origin.git"
    _git(base, "init", "-q", "--initial-branch=main", str(seed))
    (seed / "report.md").write_text("measured result")
    _git(seed, "add", "report.md")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(base, "clone", "-q", "--bare", str(seed), str(origin))
    _git(base, "clone", "-q", str(origin), str(owner))
    return owner


def start_run(
    base: Path, root: Path, receipt: dict[str, Any], claim: str
) -> dict[str, Any]:
    """Make the run folder of ``receipt`` the way a start does, and end it."""
    owner = _owner(base)
    run, lane = str(receipt["run_id"]), str(receipt["lane"])
    tree, ctx = root / "runs" / run, root / "runs" / f"{run}.ctx"
    ctx.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(tree, ignore_errors=True)
    _git(owner, "worktree", "add", "-q", "--detach", str(tree), "origin/main")
    for name, text in (
        ("prompt.txt", "the brief\n"),
        ("ledger/rows.md", f"{claim} | CLAIM | lane={lane} | run={run}\n"),
        ("run.rc", "0\n"),
    ):
        time.sleep(0.02)
        (ctx / name).parent.mkdir(exist_ok=True)
        (ctx / name).write_text(text)
    receipt.update(
        engine_rc=0,
        clone=str(owner),
        repo={"repo": "widgets", "sha": _git(tree, "rev-parse", "HEAD").strip()},
        ledger={"claim": claim},
        guard={"unit": f"onexlane-{run}", "end": {"exit": 0}},
        closeout=[],
    )
    return receipt


def ignore(tree: Path, *patterns: str) -> None:
    """Patterns the owner repository ignores, for work a check lays in the run."""
    exclude = Path(
        _git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir").strip(),
        "info",
        "exclude",
    )
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("".join(f"{pattern}\n" for pattern in patterns))
