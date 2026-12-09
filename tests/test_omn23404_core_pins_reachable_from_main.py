# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every omnibase_core sha a workflow pins must be on omnibase_core main.

A pre-squash branch commit stays fetchable for a while and then is collected,
which turned the Canonical Inference Gate red on every PR (OMN-23404).
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[1]
_SHA = r"[0-9a-f]{40}"
_WORKFLOW_PIN = re.compile(rf"OmniNode-ai/omnibase_core\.git@({_SHA})")


def core_pins(root: Path) -> dict[str, set[str]]:
    """Map each pinned omnibase_core sha to the files that pin it."""
    pins: dict[str, set[str]] = {}
    files = sorted((root / ".github" / "workflows").glob("*.yml"))
    for path in files:
        text = path.read_text(encoding="utf-8")
        for sha in _WORKFLOW_PIN.findall(text):
            pins.setdefault(sha, set()).add(str(path.relative_to(root)))
    return pins


_CORE_URL = "https://github.com/OmniNode-ai/omnibase_core.git"


def _core_clone() -> Path | None:
    home = os.environ.get("OMNI_HOME")
    candidates = [Path(home) / "omnibase_core"] if home else []
    candidates.append(_ROOT.parent / "omnibase_core")
    return next((p for p in candidates if _is_full_clone_of_main(p)), None)


def _is_full_clone_of_main(path: Path) -> bool:
    """A sibling clone counts only when it is complete and carries origin/main.

    CI clones ../omnibase_core with --depth=1 at a release tag: its history
    holds one commit, so every older pin would read as not on main.
    """
    if not (path / ".git").exists():
        return False
    shallow = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--is-shallow-repository"],
        capture_output=True,
        check=False,
        env=scrub_git_location_env(os.environ),
    )
    if shallow.returncode != 0 or shallow.stdout.strip() != b"false":
        return False
    main = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--verify", "--quiet", "origin/main"],
        capture_output=True,
        check=False,
        env=scrub_git_location_env(os.environ),
    )
    return main.returncode == 0


def test_pin_scan_finds_the_canonical_inference_pin() -> None:
    pins = core_pins(_ROOT)
    assert pins, "no omnibase_core pin found; the scan pattern is stale"
    pinned_files = {path for files in pins.values() for path in files}
    assert ".github/workflows/canonical-inference-gate.yml" in pinned_files, pins


def test_every_core_pin_is_an_ancestor_of_core_origin_main(tmp_path: Path) -> None:
    clone = _core_clone()
    if clone is None:
        # A runner without a sibling clone reads core main itself; a skip here
        # would let the merge-base control pass.
        clone = tmp_path / "omnibase_core"
        cloned = subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--bare",
                "--filter=blob:none",
                "--single-branch",
                "--branch",
                "main",
                _CORE_URL,
                str(clone),
            ],
            capture_output=True,
            check=False,
            env=scrub_git_location_env(os.environ),
        )
        assert cloned.returncode == 0, cloned.stderr.decode()
        subprocess.run(
            ["git", "-C", str(clone), "update-ref", "refs/remotes/origin/main", "HEAD"],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    stale: list[str] = []
    for sha, files in sorted(core_pins(_ROOT).items()):
        done = subprocess.run(
            [
                "git",
                "-C",
                str(clone),
                "merge-base",
                "--is-ancestor",
                sha,
                "origin/main",
            ],
            capture_output=True,
            check=False,
            env=scrub_git_location_env(os.environ),
        )
        if done.returncode != 0:
            stale.append(f"{sha[:12]} pinned in {', '.join(sorted(files))}")
    assert not stale, (
        "omnibase_core pin is not on omnibase_core origin/main (a pre-squash "
        "commit is collected and then the gate cannot fetch it). Repin to a "
        "commit on main: " + "; ".join(stale)
    )
