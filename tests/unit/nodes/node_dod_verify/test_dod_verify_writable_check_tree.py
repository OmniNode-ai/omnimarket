# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856 AC30: a command check over a read-only tree runs in a writable copy.

Real git repositories with their write bits removed, reported as read-only mounts,
stand in for the verifier's mounted trees. Every command runs in a real shell.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_dod_verify.handlers.handler_check_tree import (
    CHECK_TREE_COPY_FAILED_MARKER,
    CHECK_TREE_OFF_DEFAULT_MARKER,
    HandlerCheckTree,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_occ_replay import (
    HandlerOccReplay,
)
from omnimarket.nodes.node_dod_verify.models.model_check_tree import (
    ModelCheckTreeRequest,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from tests.unit.nodes.node_dod_verify.test_omn_16846_product_clone_freshness import (
    _git,
    _item,
    _make_origin_and_clones,
)

pytestmark = pytest.mark.unit

_WRITE_BITS = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH


def _paths(tree: Path) -> Iterator[Path]:
    """The tree and its working files. ``.git`` keeps its write bits.

    A real read-only mount fails the freshness fetch with "Read-only file
    system", which OMN-26725 covers; a cleared write bit would fail it with
    another message, so the simulation stops at the working files.
    """
    yield tree
    yield from (
        path
        for path in tree.rglob("*")
        if not path.is_symlink() and ".git" not in path.relative_to(tree).parts
    )


_MOUNTED: set[Path] = set()


def _mount_read_only(tree: Path) -> None:
    _MOUNTED.add(tree.resolve())
    for path in _paths(tree):
        path.chmod(path.stat().st_mode & ~_WRITE_BITS)


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    for name in (
        "DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE",
        "DOD_VERIFY_REFRESH_PRODUCT_CLONE",
        "DOD_VERIFY_PRODUCT_CLONE_PIN_FILE",
        "DOD_VERIFY_REQUIRE_EXACT_PRODUCT_CLONE_PIN",
        "CONTRACT_REPO_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    _MOUNTED.clear()
    real_statvfs = os.statvfs

    def statvfs(path: str) -> object:
        resolved = Path(path).resolve()
        if any(resolved.is_relative_to(tree) for tree in _MOUNTED):
            return SimpleNamespace(f_flag=os.ST_RDONLY)
        return real_statvfs(path)

    monkeypatch.setattr(os, "statvfs", statvfs)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    yield
    for path in _paths(tmp_path):
        path.chmod(path.stat().st_mode | stat.S_IWUSR)


def _mounted(tmp_path: Path) -> tuple[Path, Path]:
    """``(origin, read-only tree)`` at the head of the default branch."""
    origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    _mount_read_only(fresh)
    return origin, fresh


def _copies(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "scratch").glob("dod-verify-tree-*"))


def _run_git(repo: Path, *args: str) -> tuple[int, str, str]:
    return EvidenceCollector()._run_git(repo, *args)


def _handle(tmp_path: Path, cwd: Path | None) -> object:
    return HandlerCheckTree().handle(
        ModelCheckTreeRequest(
            run_cwd=None if cwd is None else str(cwd),
            run_token="t",
            scratch_root=str(tmp_path / "scratch"),
        ),
        _run_git,
        HandlerOccReplay.materialise,
    )


def test_a_check_that_writes_into_its_repository_passes_on_a_read_only_tree(
    tmp_path: Path,
) -> None:
    _origin, tree = _mounted(tmp_path)
    ran_in = tmp_path / "ran_in"
    command = (
        "mkdir -p .onex_state/validation && touch .onex_state/validation/report "
        f"&& test -f proof.txt && pwd -P > {ran_in}"
    )

    result = EvidenceCollector()._check_evidence_item(_item(tree, command), "OMN-1")

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert not (tree / ".onex_state").exists()
    copy = Path(ran_in.read_text().strip())
    assert copy.name == tree.name
    assert copy != tree
    assert not copy.exists()
    assert _copies(tmp_path) == []
    assert result.product_clones[0].repo_root == str(tree)


def test_the_copy_is_the_tree_at_its_head_with_its_origin_refs(
    tmp_path: Path,
) -> None:
    origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    _git(fresh, "push", "origin", "HEAD:refs/heads/side")
    _git(fresh, "fetch", "--quiet", "origin")
    head = _git(fresh, "rev-parse", "HEAD")
    _mount_read_only(fresh)
    command = (
        f'test "$(git rev-parse HEAD)" = {head} '
        '&& test "$(git rev-parse --abbrev-ref HEAD)" = dev '
        '&& test "$(git rev-parse --abbrev-ref "@{upstream}")" = origin/dev '
        f'&& test "$(git rev-parse origin/side)" = {head} '
        f'&& test "$(git config --get remote.origin.url)" = {origin} '
        '&& test -z "$(git status --porcelain)"'
    )

    result = EvidenceCollector()._check_evidence_item(_item(fresh, command), "OMN-1")

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message


def test_a_check_in_a_sub_folder_runs_in_the_same_sub_folder_of_the_copy(
    tmp_path: Path,
) -> None:
    _origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    (tmp_path / "seed" / "pkg").mkdir()
    (tmp_path / "seed" / "pkg" / "module.txt").write_text("m\n")
    _git(tmp_path / "seed", "add", "-A")
    _git(tmp_path / "seed", "commit", "-m", "third")
    _git(tmp_path / "seed", "push", "origin", "dev")
    _git(fresh, "pull", "--ff-only")
    _mount_read_only(fresh)

    result = EvidenceCollector()._check_evidence_item(
        _item(fresh / "pkg", "test -f module.txt && touch written"), "OMN-1"
    )

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert not (fresh / "pkg" / "written").exists()


def test_each_check_gets_its_own_copy(tmp_path: Path) -> None:
    _origin, tree = _mounted(tmp_path)
    collector = EvidenceCollector()

    first = collector._check_evidence_item(_item(tree, "touch left_over"), "OMN-1")
    second = collector._check_evidence_item(_item(tree, "test ! -e left_over"), "OMN-1")

    assert first.status is EnumEvidenceCheckStatus.VERIFIED, first.message
    assert second.status is EnumEvidenceCheckStatus.VERIFIED, second.message


def test_a_failing_check_stays_failed_and_its_copy_is_removed(tmp_path: Path) -> None:
    _origin, tree = _mounted(tmp_path)

    result = EvidenceCollector()._check_evidence_item(
        _item(tree, "test -f absent.txt"), "OMN-1"
    )

    assert result.status is EnumEvidenceCheckStatus.FAILED
    assert _copies(tmp_path) == []


def test_a_tree_on_another_branch_is_refused_by_name_and_not_run(
    tmp_path: Path,
) -> None:
    """Its HEAD is inside the default branch, and it tracks its own branch."""
    origin, stale, _fresh = _make_origin_and_clones(tmp_path)
    _git(stale, "push", "origin", "HEAD:refs/heads/main")
    _git(stale, "checkout", "-b", "main")
    _git(stale, "fetch", "--quiet", "origin")
    _git(stale, "branch", "--set-upstream-to=origin/main")
    _mount_read_only(stale)
    canary = tmp_path / "executed.canary"

    result = EvidenceCollector()._check_evidence_item(
        _item(stale, f"touch {canary}"), "OMN-1"
    )

    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert (
        result.unverifiable_cause
        is EnumEvidenceUnverifiableCause.PRODUCT_CLONE_OFF_DEFAULT_BRANCH
    )
    assert result.message is not None
    assert result.message.startswith(CHECK_TREE_OFF_DEFAULT_MARKER)
    assert str(stale) in result.message
    assert "on main" in result.message
    assert "default branch dev" in result.message
    assert not canary.exists()
    assert _git(origin, "rev-parse", "main") != _git(origin, "rev-parse", "dev")


def test_a_default_branch_commit_the_origin_does_not_hold_is_refused(
    tmp_path: Path,
) -> None:
    _origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    _git(fresh, "config", "user.email", "t@t.invalid")
    _git(fresh, "config", "user.name", "t")
    (fresh / "local.txt").write_text("unpushed\n")
    _git(fresh, "add", "-A")
    _git(fresh, "commit", "-m", "ahead")
    _mount_read_only(fresh)

    result = EvidenceCollector()._check_evidence_item(_item(fresh, "true"), "OMN-1")

    assert (
        result.unverifiable_cause
        is EnumEvidenceUnverifiableCause.PRODUCT_CLONE_OFF_DEFAULT_BRANCH
    ), result.message


def test_a_detached_head_is_judged_by_whether_the_default_branch_holds_it(
    tmp_path: Path,
) -> None:
    _origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    _git(fresh, "checkout", "--detach", "HEAD~1")
    _git(fresh, "config", "user.email", "t@t.invalid")
    _git(fresh, "config", "user.name", "t")
    _mount_read_only(fresh)
    held = _handle(tmp_path, fresh)
    assert held.refusal is None
    assert held.copy_root is not None
    assert _git(Path(held.copy_root), "rev-parse", "HEAD") == _git(
        fresh, "rev-parse", "HEAD"
    )
    assert (
        _git(Path(held.copy_root), "symbolic-ref", "refs/remotes/origin/HEAD")
        == "refs/remotes/origin/dev"
    )

    for path in _paths(fresh):
        path.chmod(path.stat().st_mode | stat.S_IWUSR)
    _git(fresh, "commit", "--allow-empty", "-m", "off the default branch")
    _mount_read_only(fresh)
    off = _handle(tmp_path, fresh)
    assert off.refusal is not None
    assert "on no branch" in off.refusal


def test_a_tree_whose_default_branch_is_unreadable_is_refused(tmp_path: Path) -> None:
    _origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    _git(fresh, "remote", "set-head", "origin", "--delete")
    _mount_read_only(fresh)

    tree = _handle(tmp_path, fresh)

    assert tree.refusal is not None
    assert "<unreadable>" in tree.refusal


def test_a_writable_tree_is_run_in_as_it_stands(tmp_path: Path) -> None:
    """A lane worktree on its own branch is what that run is asked to judge."""
    _origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    _git(fresh, "checkout", "-b", "lane-branch")
    _git(fresh, "push", "-u", "origin", "lane-branch")

    result = EvidenceCollector()._check_evidence_item(
        _item(fresh, "touch written_here"), "OMN-1"
    )

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert (fresh / "written_here").exists()
    assert _copies(tmp_path) == []


def test_no_directory_and_no_repository_are_left_as_they_are(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()

    assert _handle(tmp_path, None).run_cwd is None
    assert _handle(tmp_path, plain).run_cwd == str(plain)


def test_a_dirty_read_only_tree_is_still_refused_by_the_freshness_read(
    tmp_path: Path,
) -> None:
    _origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    (fresh / "marker.txt").write_text("hand edit\n")
    _mount_read_only(fresh)

    result = EvidenceCollector()._check_evidence_item(_item(fresh, "true"), "OMN-1")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert "PRODUCT_CLONE_NOT_FRESH" in (result.message or "")


def test_a_copy_that_cannot_be_made_is_not_run_and_never_runs_in_place(
    tmp_path: Path,
) -> None:
    class _NoClone(EvidenceCollector):
        def _run_git(self, repo: Path, *args: str) -> tuple[int, str, str]:
            if args and args[0] == "clone":
                return 128, "", "fatal: no"
            return super()._run_git(repo, *args)

    _origin, tree = _mounted(tmp_path)
    canary = tmp_path / "executed.canary"

    result = _NoClone()._check_evidence_item(_item(tree, f"touch {canary}"), "OMN-1")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert (
        result.unverifiable_cause
        is EnumEvidenceUnverifiableCause.HERMETIC_ENV_UNAVAILABLE
    )
    assert (result.message or "").startswith(CHECK_TREE_COPY_FAILED_MARKER)
    assert not canary.exists()


def test_the_contract_folder_variable_points_into_the_copy(tmp_path: Path) -> None:
    _origin, tree = _mounted(tmp_path)
    copied = _handle(tmp_path, tree)

    assert HandlerCheckTree.relocate(copied, str(tree / "contracts")) == str(
        Path(copied.copy_root) / "contracts"
    )
    assert HandlerCheckTree.relocate(copied, str(tmp_path)) == str(tmp_path)


def test_a_read_only_folder_on_a_writable_mount_is_left_as_it_is(
    tmp_path: Path,
) -> None:
    """A scratch tree made read-only by file mode is not a mounted tree."""
    _origin, _stale, fresh = _make_origin_and_clones(tmp_path)
    for path in _paths(fresh):
        path.chmod(path.stat().st_mode & ~_WRITE_BITS)

    tree = _handle(tmp_path, fresh)

    assert tree.run_cwd == str(fresh)
    assert tree.copy_root is None


def test_a_sibling_the_command_names_is_copied_beside_the_tree(
    tmp_path: Path,
) -> None:
    _origin, stale, fresh = _make_origin_and_clones(tmp_path)
    _git(stale, "pull", "--ff-only")
    _mount_read_only(fresh)
    _mount_read_only(stale)
    ran_in = tmp_path / "ran_in"
    command = (
        "test ! -e ../absent && test -f ../stale/proof.txt && "
        f"touch ../stale/written && pwd -P > {ran_in}"
    )

    result = EvidenceCollector()._check_evidence_item(_item(fresh, command), "OMN-1")

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert not (stale / "written").exists()
    assert not Path(ran_in.read_text().strip()).parent.exists()


def test_a_named_sibling_off_its_default_branch_is_refused(tmp_path: Path) -> None:
    _origin, stale, fresh = _make_origin_and_clones(tmp_path)
    _git(stale, "checkout", "-b", "main")
    _mount_read_only(fresh)
    _mount_read_only(stale)

    result = EvidenceCollector()._check_evidence_item(
        _item(fresh, "test -f ../stale/marker.txt"), "OMN-1"
    )

    assert (
        result.unverifiable_cause
        is EnumEvidenceUnverifiableCause.PRODUCT_CLONE_OFF_DEFAULT_BRANCH
    ), result.message
    assert str(stale) in (result.message or "")
    assert _copies(tmp_path) == []
