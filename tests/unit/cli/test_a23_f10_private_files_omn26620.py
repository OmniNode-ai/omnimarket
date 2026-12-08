# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f10, item 5: what onex keeps under ~/.omninode is private.

A customer-path run (umask 002) found ~/.omninode and ~/.omninode/delegation at 0775 and
model_tests.lock, model_tests.json and delegation.sqlite.metering-refresh.lock at 0664.

Failure modes: a folder onex creates is open to others (P1); a file onex creates is open to
others (P2); a folder or file an older onex left open stays open (P3); a folder that is not
this user's is changed (P4, guarded by the owner check in the helper).
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.cli.test_a23_f10_models_add_customer_words_omn26620 import (
    KEY,
    MODEL,
    ONEX,
    _env,
    _Fake,
    fake,
)

pytestmark = pytest.mark.unit
__all__ = ["fake"]


def _run(home: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*ONEX, *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=_env(home),
        cwd=home,
        timeout=170,
        check=False,
        preexec_fn=lambda: os.umask(0o002),
    )


def _loose(home: Path) -> list[str]:
    root = home / ".omninode"
    found = [root, *root.rglob("*")] if root.exists() else []
    return [
        f"{path.relative_to(home)} {stat.S_IMODE(path.stat().st_mode):o}"
        for path in found
        if not path.is_symlink() and path.stat().st_mode & 0o077
    ]


def _add_and_list(home: Path, port: int) -> None:
    added = _run(
        home,
        "models",
        "add",
        "openai_compatible",
        "--url",
        f"http://127.0.0.1:{port}",
        "--model",
        MODEL,
        stdin=KEY + "\n",
    )
    assert added.returncode == 0, added.stdout + added.stderr
    listed = _run(home, "models", "list")
    assert listed.returncode == 0, listed.stdout + listed.stderr


def test_what_onex_creates_under_omninode_is_private(
    fake: _Fake, tmp_path: Path
) -> None:
    """P1, P2."""
    _add_and_list(tmp_path, fake.server_port)
    names = {p.name for p in (tmp_path / ".omninode").rglob("*")}
    assert {"model_tests.json", "model_tests.lock", "delegation.sqlite"} <= names, names
    assert _loose(tmp_path) == []


def test_what_an_older_onex_left_open_is_tightened(fake: _Fake, tmp_path: Path) -> None:
    """P3."""
    folder = tmp_path / ".omninode" / "delegation"
    folder.mkdir(parents=True)
    for loose in ("model_tests.json", "model_tests.lock"):
        (folder / loose).write_text("{}" if loose.endswith(".json") else "")
        (folder / loose).chmod(0o664)
    folder.chmod(0o775)
    folder.parent.chmod(0o775)
    _add_and_list(tmp_path, fake.server_port)
    assert _loose(tmp_path) == []
