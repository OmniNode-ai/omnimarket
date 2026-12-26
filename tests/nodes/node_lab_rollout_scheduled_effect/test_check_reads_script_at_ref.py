# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check after a lab roll runs the smoke script committed at a ref, never a clone's checked-out copy (OMN-28151).

On 2026-12-22 the clone the check named had nine changed files, so it stopped following dev. For over an hour after the
script's fix was on dev, the clone still held the version that reads the wrong database and fails every build.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_check as module,
)

pytestmark = pytest.mark.unit

SCRIPT = "lab/smoke.sh"
CORRELATION = "0d32dcc9-7686-4907-9184-498acceecdcf"
GOOD = f"""echo "== delegation_events row for correlation {CORRELATION} =="
echo "{CORRELATION}|answered"
"""
OLD = "echo 'read the wrong database' >&2; exit 1\n"


def _git(repo: Path, *args: str) -> None:
    ident = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    subprocess.run(
        ["git", *ident, "-C", str(repo), *args],
        check=True,
        env=scrub_git_location_env(os.environ),
    )


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone whose dev ref holds the fixed script while its checkout is behind and locally changed."""
    repo = tmp_path / "clone"
    (repo / "lab").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "dev")
    (repo / SCRIPT).write_text(OLD)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "the old script")
    _git(repo, "checkout", "-q", "-b", "fixed")
    (repo / SCRIPT).write_text(GOOD)
    _git(repo, "commit", "-q", "-am", "the fixed script")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "fixed")
    _git(repo, "checkout", "-q", "dev")
    return repo


def _run(
    argv: Sequence[str], env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    """git and bash for real, the cluster always ready."""
    if argv[0] == "kubectl":
        return subprocess.CompletedProcess(list(argv), 0, "", "")
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        check=False,
        env={**scrub_git_location_env(os.environ), **(env or {})},
    )


def _check(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[bool, bool, str]:
    assert module.main([*args, "--rollout-timeout", "1s", "lab"], run=_run) == 0
    out = json.loads(capsys.readouterr().out)
    return out["signin_ok"], out["answer_ok"], out["detail"]


def test_the_script_is_the_one_at_the_ref(
    clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    at_ref = ("--overlay-clone", str(clone), "--ref", "refs/remotes/origin/dev")
    assert _check(capsys, *at_ref, "--smoke-script", SCRIPT) == (True, True, "")
    # Positive control: the clone's own file, which the check used to run, still fails.
    signed_in, answered, detail = _check(capsys, "--smoke-script", str(clone / SCRIPT))
    assert (signed_in, answered) == (False, False)
    assert "wrong database" in detail


def test_local_changes_in_the_clone_change_nothing(
    clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (clone / SCRIPT).write_text("exit 7\n")
    at_ref = ("--overlay-clone", str(clone), "--ref", "refs/remotes/origin/dev")
    assert _check(capsys, *at_ref, "--smoke-script", SCRIPT) == (True, True, "")
    assert (clone / SCRIPT).read_text() == "exit 7\n"


def test_the_files_the_script_calls_come_with_it(
    clone: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The script calls a program beside it that reads a config file elsewhere in the tree (OMN-27589)."""
    here = '$(dirname "${BASH_SOURCE[0]}")'
    calls_guard = f'bash "{here}/guard.sh" || exit 1\n{GOOD}'
    _git(clone, "checkout", "-q", "fixed")
    (clone / "config").mkdir()
    (clone / "config/cluster.txt").write_text("the lab\n")
    (clone / "lab/guard.sh").write_text(
        f'grep -q "the lab" "{here}/../config/cluster.txt"\n'
    )
    (clone / SCRIPT).write_text(calls_guard)
    _git(clone, "add", ".")
    _git(clone, "commit", "-q", "-m", "the script asks a guard first")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "fixed")
    _git(clone, "checkout", "-q", "dev")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    at_ref = ("--overlay-clone", str(clone), "--ref", "refs/remotes/origin/dev")
    assert _check(capsys, *at_ref, "--smoke-script", SCRIPT) == (True, True, "")
    # Positive control: the same script alone in the empty folder, which is how the check used to run it.
    alone = empty / "smoke.sh"
    alone.write_text(calls_guard)
    assert _check(capsys, "--smoke-script", str(alone))[:2] == (False, False)


def test_a_script_that_cannot_be_read_passes_nothing(
    clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    at_ref = ("--overlay-clone", str(clone), "--ref", "refs/remotes/origin/gone")
    signed_in, answered, detail = _check(capsys, *at_ref, "--smoke-script", SCRIPT)
    assert (signed_in, answered) == (False, False)
    assert "refs/remotes/origin/gone" in detail


def test_a_clone_without_a_ref_is_refused(clone: Path) -> None:
    with pytest.raises(SystemExit):
        module.main(
            [
                "--overlay-clone",
                str(clone),
                "--smoke-script",
                SCRIPT,
                "--rollout-timeout",
                "1s",
                "lab",
            ],
            run=_run,
        )
