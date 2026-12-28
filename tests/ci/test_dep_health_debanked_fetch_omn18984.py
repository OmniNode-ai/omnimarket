# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reading a commit the checkout lacks never cuts the checkout's history short (OMN-18984).

A fetch with a depth limit typed in any worktree marks the whole shared repository shallow,
and every other worktree of it then has no merge base with its base branch.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = pytest.mark.unit

_SUBJECT = Path(__file__).with_name("test_dep_health_debanked_ledger.py")


def _git(cwd: Path, *args: str) -> str:
    identity = (
        "user.name=t",
        "user.email=t@example.invalid",
        "commit.gpgsign=false",
        f"core.hooksPath={os.devnull}",
    )
    options = [part for setting in identity for part in ("-c", setting)]
    done = subprocess.run(
        ["git", *options, "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def test_a_missing_commit_is_read_without_marking_the_checkout_shallow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location("debanked_ledger_subject", _SUBJECT)
    assert spec is not None
    assert spec.loader is not None
    subject = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(subject)

    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--quiet", "--initial-branch=dev")
    baseline = origin / subject.BASELINE
    baseline.parent.mkdir(parents=True)
    for number in (1, 2, 3):
        baseline.write_text(json.dumps({"findings": [{"n": number}]}))
        _git(origin, "add", "-A")
        _git(origin, "commit", "--quiet", "-m", str(number))
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", "--quiet", f"file://{origin}", str(checkout))
    baseline.write_text(json.dumps({"findings": [{"n": 4}]}))
    _git(origin, "commit", "--quiet", "-am", "4")
    missing = _git(origin, "rev-parse", "HEAD")

    monkeypatch.setattr(subject, "REPO_ROOT", checkout)
    monkeypatch.setattr(subject, "DEBANK_COMMIT", missing)

    assert subject._baseline_at(missing) == {'{"n": 4}': 1}
    assert subject._baseline_at(f"{missing}^") == {'{"n": 3}': 1}
    assert _git(checkout, "rev-parse", "--is-shallow-repository") == "false"
