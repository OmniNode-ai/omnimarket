# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856: a command check on a read-only tree runs in a writable clone of it.

The deployed runtime mounts its product clones read-only, so a check that writes into its
repository was recorded failed. A mounted tree whose HEAD is not on the default branch is
refused by name and its command is not run.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    LAB_WORK_WORKSPACE_ROOT_ENV,
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

_WRITE = "echo x > marker.txt && test -f marker.txt"
_REFUSED = "PRODUCT_TREE_OFF_DEFAULT_BRANCH"


def _git(cwd: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    return subprocess.run(
        ["git", "-C", str(cwd), *identity, *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(repo: Path, name: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n")
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", name)


def _lock(root: Path) -> None:
    """Make the tree read-only, as a read-only mount presents it."""
    for current, _dirs, files in os.walk(root, topdown=False):
        for path in [Path(current, f) for f in files] + [Path(current)]:
            path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o222)


def _unlock(root: Path) -> None:
    for current, _dirs, files in os.walk(root):
        for path in [Path(current)] + [Path(current, f) for f in files]:
            path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR)


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A clone on ``dev`` whose origin also holds ``side`` and ``main``."""
    registry = tmp_path / "registry"
    scratch = tmp_path / "scratch"
    registry.mkdir()
    scratch.mkdir()
    monkeypatch.setenv("OMNI_HOME", str(registry))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    for name in (
        "CONTRACT_REPO_DIR",
        "DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE",
        "DOD_VERIFY_REFRESH_PRODUCT_CLONE",
        "DOD_VERIFY_PRODUCT_CLONE_PIN_FILE",
        "DOD_VERIFY_REQUIRE_EXACT_PRODUCT_CLONE_PIN",
        LAB_WORK_WORKSPACE_ROOT_ENV,
    ):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)

    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "dev")
    _commit(seed, "base.txt")
    _git(seed, "branch", "main")
    _commit(seed, "sub/here.txt")
    _git(seed, "branch", "side")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    tree = registry / "omnimarket"
    _git(tmp_path, "clone", "-q", str(origin), str(tree))
    yield tree
    _unlock(tree)


def _mount(tree: Path) -> None:
    """Mount the tree as the deployed runtime does: pinned at its own HEAD, read-only."""
    pins = tree.parent.parent / "pins.json"
    pin = {
        "repo_root": os.path.realpath(tree),
        "pinned_sha": _git(tree, "rev-parse", "HEAD"),
        "upstream_ref": "HEAD at deploy job start",
        "recorded_at": "2026-12-30T00:00:00Z",
    }
    pins.write_text(json.dumps({"version": 1, "pins": [pin]}))
    os.environ["DOD_VERIFY_PRODUCT_CLONE_PIN_FILE"] = str(pins)
    _lock(tree)


def _check(command: str, cwd: Path | None) -> dict[str, str]:
    check = {"check_type": "command", "check_value": command}
    if cwd is not None:
        check["cwd"] = str(cwd)
    return check


def _run(
    cwd: Path | None, *commands: str, contract: Path | None = None
) -> ModelEvidenceCheckResult:
    item = {
        "id": "dod-omn25856-tree",
        "description": "tree",
        "checks": [_check(command, cwd) for command in commands],
    }
    return EvidenceCollector()._check_evidence_item(item, "OMN-25856", contract)


def _verified(result: ModelEvidenceCheckResult) -> None:
    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message


def _refused(result: ModelEvidenceCheckResult, ran: Path) -> str:
    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert (
        result.unverifiable_cause
        is EnumEvidenceUnverifiableCause.PRODUCT_CLONE_OFF_DEFAULT_BRANCH
    )
    assert _REFUSED in (result.message or "")
    assert not ran.exists()
    return result.message or ""


def test_a_check_that_writes_into_a_read_only_tree_is_verified(
    clone: Path, tmp_path: Path
) -> None:
    _mount(clone)

    _verified(_run(clone, _WRITE))

    assert not (clone / "marker.txt").exists()
    # The clone is gone once the check has run.
    assert not list((tmp_path / "scratch").rglob("marker.txt"))
    assert not list((tmp_path / "scratch").rglob("base.txt"))


def test_each_check_gets_its_own_clone(clone: Path) -> None:
    _mount(clone)

    _verified(_run(clone, _WRITE, "test ! -e marker.txt"))


def test_a_check_in_a_subdirectory_runs_there_in_the_clone(clone: Path) -> None:
    _mount(clone)

    _verified(_run(clone / "sub", "test -f here.txt && echo x > marker.txt"))


def test_a_check_with_no_declared_cwd_runs_in_a_clone_of_the_contract_tree(
    clone: Path,
) -> None:
    _commit(clone, "contracts/OMN-25856.yaml")
    _git(clone, "push", "-q", "origin", "dev")
    _mount(clone)

    _verified(_run(None, _WRITE, contract=clone / "contracts" / "OMN-25856.yaml"))

    assert not (clone / "marker.txt").exists()


def test_the_clone_holds_head_and_the_refs_of_the_mounted_tree(clone: Path) -> None:
    (clone / "untracked.txt").write_text("x\n")
    head = _git(clone, "rev-parse", "HEAD")
    side = _git(clone, "rev-parse", "origin/side")
    url = _git(clone, "remote", "get-url", "origin")
    # A detached source, so the clone does not inherit origin/HEAD by itself.
    _git(clone, "checkout", "-q", "--detach")
    _mount(clone)

    _verified(
        _run(
            clone,
            "test ! -e untracked.txt",
            f'test "$(git rev-parse HEAD)" = {head}',
            f'test "$(git rev-parse origin/side)" = {side}',
            f'test "$(git remote get-url origin)" = {url}',
            'test "$(git symbolic-ref refs/remotes/origin/HEAD)" = '
            "refs/remotes/origin/dev",
        )
    )


def test_a_writable_tree_is_the_tree_the_check_runs_in(clone: Path) -> None:
    _git(clone, "checkout", "-q", "-b", "feature", "--track", "origin/dev")

    _verified(_run(clone, _WRITE))

    assert (clone / "marker.txt").exists()


def test_a_tree_whose_repository_is_writable_is_the_tree_the_check_runs_in(
    clone: Path,
) -> None:
    _git(clone, "checkout", "-q", "main")
    clone.chmod(0o555)

    _verified(_run(clone, f'test "$PWD" = {clone}'))


def test_a_directory_that_is_no_repository_is_left_alone(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = clone.parent / "plain"
    plain.mkdir()
    (plain / "here.txt").write_text("x\n")
    _lock(plain)
    monkeypatch.chdir(plain)

    try:
        _verified(_run(plain, "test -f here.txt"))
    finally:
        _unlock(plain)


def test_a_tree_on_another_branch_is_refused_by_name(
    clone: Path, tmp_path: Path
) -> None:
    _git(clone, "checkout", "-q", "main")
    _mount(clone)

    result = _run(clone, f"touch {tmp_path}/ran")

    message = _refused(result, tmp_path / "ran")
    # The pin is the tree's own HEAD, so the freshness read alone calls it current.
    assert result.product_clones[0].behind_count == 0
    assert str(clone) in message
    assert "branch main, not the default branch dev" in message


def test_a_default_branch_with_a_commit_origin_lacks_is_refused(
    clone: Path, tmp_path: Path
) -> None:
    _commit(clone, "local.txt")
    _mount(clone)

    _refused(_run(clone, f"touch {tmp_path}/ran"), tmp_path / "ran")


def test_a_detached_head_on_the_default_branch_is_judged(clone: Path) -> None:
    _git(clone, "checkout", "-q", "--detach", "origin/dev~1")
    _mount(clone)

    ok, message = EvidenceCollector()._run_command_check(
        _check(_WRITE, clone), "OMN-25856"
    )

    assert ok, message


def test_the_command_runner_itself_refuses_a_head_off_the_default_branch(
    clone: Path, tmp_path: Path
) -> None:
    _git(clone, "checkout", "-q", "--detach")
    _commit(clone, "local.txt")
    _mount(clone)

    ok, message = EvidenceCollector()._run_command_check(
        _check(f"touch {tmp_path}/ran", clone), "OMN-25856"
    )

    assert not ok
    assert _REFUSED in message
    assert not (tmp_path / "ran").exists()


def test_a_tree_whose_default_branch_cannot_be_read_is_refused(
    clone: Path, tmp_path: Path
) -> None:
    _git(clone, "remote", "set-head", "origin", "--delete")
    _mount(clone)

    message = _refused(
        _run(None, f"touch {tmp_path}/ran", contract=clone / "contracts" / "c.yaml"),
        tmp_path / "ran",
    )

    assert "default branch that cannot be read" in message


def test_a_directory_head_does_not_hold_is_not_run_rather_than_failed(
    clone: Path, tmp_path: Path
) -> None:
    (clone / "untracked_dir").mkdir()
    _mount(clone)

    result = _run(clone / "untracked_dir", f"touch {tmp_path}/ran")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert "not a directory at HEAD" in (result.message or "")
    assert not (tmp_path / "ran").exists()


def test_a_clone_that_cannot_be_made_is_not_run_rather_than_failed(
    clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_dod_verify.handlers import handler_occ_replay

    monkeypatch.setattr(
        handler_occ_replay, "materialise_checkout", lambda *_args: False
    )
    _mount(clone)

    result = _run(clone, f"touch {tmp_path}/ran")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert "could not clone" in (result.message or "")
    assert not (tmp_path / "ran").exists()


def test_an_onex_check_keeps_the_workspace_root_of_the_mounted_tree(
    clone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "onex"
    stub.write_text(f'#!/bin/sh\ntest "${LAB_WORK_WORKSPACE_ROOT_ENV}" = "$1"\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    _mount(clone)

    _verified(_run(clone, f"onex {clone.parent}"))


def _sibling(clone: Path, tmp_path: Path, name: str) -> Path:
    sibling = clone.parent / name
    _git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(sibling))
    return sibling


def test_a_sibling_tree_named_by_a_relative_path_is_still_found(
    clone: Path, tmp_path: Path
) -> None:
    sibling = _sibling(clone, tmp_path, "omnibase_core")
    _mount(clone)

    _verified(
        _run(
            clone,
            "test -f ${UNSET:-../omnibase_core}/base.txt && "
            "test -f ../omnimarket/base.txt",
        )
    )

    # Removing the clone removes the copy, never the tree it was made from.
    assert (sibling / "base.txt").exists()
    assert not list((tmp_path / "scratch").rglob("base.txt"))


def test_only_a_sibling_the_command_names_is_checked_out(
    clone: Path, tmp_path: Path
) -> None:
    _sibling(clone, tmp_path, "omnibase_core")
    _mount(clone)

    _verified(_run(clone, 'test "$(ls "$(dirname "$PWD")")" = omnimarket'))


def test_a_named_folder_that_is_no_repository_is_left_out(clone: Path) -> None:
    (clone.parent / "plain_peer").mkdir()
    _mount(clone)

    _verified(_run(clone, "test ! -e ../plain_peer"))


def test_a_sibling_that_cannot_be_checked_out_is_not_run_rather_than_failed(
    clone: Path, tmp_path: Path
) -> None:
    sibling = clone.parent / "unborn"
    sibling.mkdir()
    _git(sibling, "init", "-q")
    _mount(clone)

    result = _run(clone, f"ls ../unborn; touch {tmp_path}/ran")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert "could not clone the sibling" in (result.message or "")
    assert not (tmp_path / "ran").exists()
