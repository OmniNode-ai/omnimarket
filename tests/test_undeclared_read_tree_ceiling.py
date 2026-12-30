# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The whole-tree undeclared read check holds a count ceiling on today's undeclared reads (OMN-26424, AC7).

The diff check refuses a read a change ADDS. The tree check counts the reads no overlay declares in every in-scope file against a
ceiling in .onex_ratchets: a count above it is refused (the ceiling never rises), a count below it is refused until the ceiling
is lowered (it only falls). The ceiling is a number, not a list of exceptions.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check import (
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_UNREAD,
    main,
)

pytestmark = pytest.mark.unit

REGISTER = {
    "schema_version": 1,
    "declared_env": ["host:* ONEX_DECLARED_ONE=value"],
}


def _repo(tmp_path: Path, source: str) -> tuple[Path, Path]:
    roots = tmp_path / "roots" / "declared_settings"
    roots.mkdir(parents=True)
    (roots / "overlay.yaml").write_text(yaml.safe_dump(REGISTER))
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "x.py").write_text(source)
    return repo, tmp_path / "roots"


def _ceiling(tmp_path: Path, count: int) -> Path:
    path = tmp_path / "ceiling.yaml"
    path.write_text(
        yaml.safe_dump({"schema_version": 1, "ceiling": {"undeclared_reads": count}})
    )
    return path


def _run(repo: Path, roots: Path, ceiling: Path) -> int:
    return main(
        [
            "--tree-ceiling",
            str(ceiling),
            "--repo-root",
            str(repo),
            "--overlays-root",
            str(roots),
        ]
    )


UNDECLARED = 'a = os.environ["ONEX_OLD_UNDECLARED"]\n'


def test_a_tree_at_the_ceiling_passes(tmp_path: Path) -> None:
    repo, roots = _repo(tmp_path, UNDECLARED)
    assert _run(repo, roots, _ceiling(tmp_path, 1)) == EXIT_OK


def test_a_tree_above_the_ceiling_is_refused_and_names_the_reads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, roots = _repo(
        tmp_path, UNDECLARED + 'b = os.environ["ONEX_NEW_UNDECLARED"]\n'
    )
    assert _run(repo, roots, _ceiling(tmp_path, 1)) == EXIT_REFUSED
    err = capsys.readouterr().err
    assert "src/pkg/x.py:2 reads env ONEX_NEW_UNDECLARED" in err
    assert "ceiling is 1" in err


def test_a_tree_below_the_ceiling_is_refused_until_the_ceiling_is_lowered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, roots = _repo(tmp_path, 'a = os.environ["ONEX_DECLARED_ONE"]\n')
    assert _run(repo, roots, _ceiling(tmp_path, 1)) == EXIT_REFUSED
    assert "STALE" in capsys.readouterr().err


def test_a_tree_with_no_register_is_unread(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, UNDECLARED)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _run(repo, empty, _ceiling(tmp_path, 1)) == EXIT_UNREAD


def test_the_committed_ceiling_is_a_non_negative_count() -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / ".onex_ratchets/undeclared_read_ceiling.yaml"
    )
    value = yaml.safe_load(path.read_text())["ceiling"]["undeclared_reads"]
    assert isinstance(value, int)
    assert value >= 0


def test_the_same_read_repeated_in_one_file_counts_once(tmp_path: Path) -> None:
    repo, roots = _repo(tmp_path, UNDECLARED + UNDECLARED)
    assert _run(repo, roots, _ceiling(tmp_path, 1)) == EXIT_OK
