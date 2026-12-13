# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The whole-tree undeclared read check holds a shrink-only baseline of today's undeclared reads (OMN-26424, AC7).

The diff check refuses a read a change ADDS. The tree check judges every in-scope file against the baseline file: a read no
overlay declares and the baseline does not list is refused (the baseline never widens), and a baseline line that is no
longer an undeclared read is refused too (the baseline only shrinks).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check import (
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_UNREAD,
    baseline_key,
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


def _run(repo: Path, roots: Path, baseline: Path) -> int:
    return main(
        [
            "--tree-baseline",
            str(baseline),
            "--repo-root",
            str(repo),
            "--overlays-root",
            str(roots),
        ]
    )


UNDECLARED = 'a = os.environ["ONEX_OLD_UNDECLARED"]\n'
LISTED = baseline_key("src/pkg/x.py", "env", "ONEX_OLD_UNDECLARED") + "\n"


def test_a_listed_undeclared_read_passes(tmp_path: Path) -> None:
    repo, roots = _repo(tmp_path, UNDECLARED)
    baseline = tmp_path / "baseline.txt"
    baseline.write_text("# today's undeclared reads\n" + LISTED)
    assert _run(repo, roots, baseline) == EXIT_OK


def test_an_unlisted_undeclared_read_is_refused_and_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, roots = _repo(
        tmp_path, UNDECLARED + 'b = os.environ["ONEX_NEW_UNDECLARED"]\n'
    )
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(LISTED)
    assert _run(repo, roots, baseline) == EXIT_REFUSED
    assert "src/pkg/x.py:2 reads env ONEX_NEW_UNDECLARED" in capsys.readouterr().err


def test_a_baseline_line_that_is_no_longer_undeclared_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, roots = _repo(tmp_path, 'a = os.environ["ONEX_DECLARED_ONE"]\n')
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(LISTED)
    assert _run(repo, roots, baseline) == EXIT_REFUSED
    assert "STALE" in capsys.readouterr().err


def test_a_tree_with_no_register_is_unread(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, UNDECLARED)
    empty = tmp_path / "empty"
    empty.mkdir()
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(LISTED)
    assert _run(repo, empty, baseline) == EXIT_UNREAD


def test_the_committed_baseline_lists_only_sorted_unique_lines() -> None:
    path = (
        Path(__file__).resolve().parents[1] / "scripts/ci/undeclared_reads_baseline.txt"
    )
    lines = [
        line
        for line in path.read_text().splitlines()
        if line and not line.startswith("#")
    ]
    assert lines == sorted(set(lines))
