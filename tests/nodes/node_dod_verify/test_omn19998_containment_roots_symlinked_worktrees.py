# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Containment accepts a symlinked ``omni_worktrees`` and still refuses escapes."""

from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
    containment_roots,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """OMNI_HOME whose omni_worktrees is a symlink to another volume."""
    home = tmp_path / "registry"
    home.mkdir()
    volume = tmp_path / "nvme" / "omni_worktrees"
    tree = volume / "OMN-1" / "repo"
    (tree / "src").mkdir(parents=True)
    (tree / "src" / "a.py").write_text("x = 1\n")
    (home / "omni_worktrees").symlink_to(volume, target_is_directory=True)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "b.py").write_text("y = 2\n")
    monkeypatch.setenv("OMNI_HOME", str(home))
    return home, tree, outside


def test_containment_roots_names_both_resolved_roots(
    lab: tuple[Path, Path, Path],
) -> None:
    home, tree, _ = lab
    roots = containment_roots(str(home))
    assert roots == (home.resolve(), (home / "omni_worktrees").resolve())
    assert tree.is_relative_to(roots[1])


def test_resolve_cwd_passes_inside_symlinked_worktrees(
    lab: tuple[Path, Path, Path],
) -> None:
    home, tree, _ = lab
    resolved, error = EvidenceCollector()._resolve_cwd(
        str(home / "omni_worktrees" / "OMN-1" / "repo"), "OMN-1"
    )
    assert error is None
    assert resolved == str(tree.resolve())


def test_resolve_cwd_refuses_outside_both_roots(
    lab: tuple[Path, Path, Path],
) -> None:
    _, _, outside = lab
    resolved, error = EvidenceCollector()._resolve_cwd(str(outside), "OMN-1")
    assert resolved is None
    assert error is not None
    assert "escapes OMNI_HOME containment" in error
    assert "omni_worktrees" in error


def test_resolve_cwd_refuses_dotdot(lab: tuple[Path, Path, Path]) -> None:
    home, _, _ = lab
    resolved, error = EvidenceCollector()._resolve_cwd(
        str(home / "omni_worktrees" / ".." / ".."), "OMN-1"
    )
    assert resolved is None
    assert error is not None


def test_file_exists_passes_inside_symlinked_worktrees(
    lab: tuple[Path, Path, Path],
) -> None:
    home, _, _ = lab
    ok, msg = EvidenceCollector()._run_file_exists_check(
        {"path": str(home / "omni_worktrees" / "OMN-1" / "repo" / "src" / "a.py")}
    )
    assert ok, msg


def test_file_exists_refuses_outside_and_dotdot(
    lab: tuple[Path, Path, Path],
) -> None:
    home, _, outside = lab
    collector = EvidenceCollector()
    ok, msg = collector._run_file_exists_check({"path": str(outside / "b.py")})
    assert not ok
    assert "omni_worktrees" in msg
    ok, msg = collector._run_file_exists_check(
        {"path": str(home / "omni_worktrees" / ".." / ".." / "elsewhere" / "b.py")}
    )
    assert not ok
