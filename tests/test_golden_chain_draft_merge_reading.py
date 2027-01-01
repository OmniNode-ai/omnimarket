# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Draft merge reading over a real temporary clone (OMN-28975)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_draft_merge_reading_effect.handler import (
    HandlerDraftMergeReading,
    hunk_on_base,
    split_hunks,
)
from omnimarket.nodes.node_draft_merge_reading_effect.models import (
    EnumDraftMergeReading,
    ModelDraftMergeReadingRequest,
    ModelDraftUnderReading,
)

pytestmark = pytest.mark.unit

LINES = [f"line {n}" for n in range(30)]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout.strip()


def _commit(
    repo: Path, branch: str, start: str, edits: dict[int, str], path: str = "f.txt"
) -> str:
    _git(repo, "checkout", "-q", "-B", branch, start)
    target = repo / path
    lines = target.read_text().split("\n")[:-1] if target.exists() else list(LINES)
    for index, text in edits.items():
        lines[index] = text
    target.write_text("\n".join(lines) + "\n")
    _git(repo, "add", path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", branch)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "clones" / "demo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "f.txt").write_text("\n".join(LINES) + "\n")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "start")
    start = _git(repo, "rev-parse", "HEAD")
    heads = {
        "same": _commit(repo, "same", start, {2: "fixed"}),
        "fresh": _commit(repo, "fresh", start, {20: "new work"}),
        "clash": _commit(repo, "clash", start, {2: "other fix"}),
        "older": _commit(repo, "older", start, {20: "older work"}),
        "settled": _commit(repo, "settled", start, {2: "fixed", 25: "also"}),
    }
    base = _commit(repo, "landed", start, {2: "fixed", 25: "also"})
    base = _commit(repo, "landed", base, {25: "also, then reworked"})
    _git(repo, "update-ref", "refs/remotes/origin/dev", base)
    return tmp_path, heads


def test_each_draft_gets_a_reading_and_the_clone_is_untouched(
    clone: tuple[Path, dict[str, str]],
) -> None:
    root, heads = clone
    before = _git(root / "clones" / "demo", "count-objects", "-v")
    names = ["same", "fresh", "clash", "older", "settled"]
    drafts = tuple(
        ModelDraftUnderReading(
            repo="demo", number=n, ticket="T-1" if name in ("fresh", "older") else "",
            head_sha=heads[name], base_ref="dev",
            created_at="2000-01-02" if name == "fresh" else "2000-01-01",
        )
        for n, name in enumerate(names)
    )  # fmt: skip
    result = HandlerDraftMergeReading().handle(
        ModelDraftMergeReadingRequest(
            drafts=(*drafts, ModelDraftUnderReading(repo="absent", number=9)),
            clones_root=str(root / "clones"),
            scratch_dir=str(root / "scratch"),
        )
    )
    rows = {row.number: row for row in result.rows}
    assert rows[0].reading is EnumDraftMergeReading.NOTHING
    assert rows[1].reading is EnumDraftMergeReading.CHANGES
    assert (rows[1].merge_files, rows[1].hunks, rows[1].hunks_on_base) == (1, 1, 0)
    assert rows[2].reading is EnumDraftMergeReading.CONFLICT
    assert rows[3].newer_same_files == (1,)
    assert rows[1].newer_same_files == ()
    assert rows[4].reading is EnumDraftMergeReading.CONFLICT
    assert (rows[4].hunks, rows[4].hunks_on_base) == (2, 1)
    assert rows[9].reading is EnumDraftMergeReading.UNREAD
    assert all(row.detail for row in result.rows)
    assert _git(root / "clones" / "demo", "count-objects", "-v") == before


def test_a_deletion_counts_as_on_base_only_once_the_lines_are_gone() -> None:
    patch = "@@ -1,3 +1,2 @@\n a\n-b\n c\n"
    ((before, after),) = split_hunks(patch)
    assert hunk_on_base(before, after, "a\nc\n")
    assert not hunk_on_base(before, after, "a\nb\nc\n")
    assert not hunk_on_base(before, after, "a\nb\nc\nd\na\nc\n")
