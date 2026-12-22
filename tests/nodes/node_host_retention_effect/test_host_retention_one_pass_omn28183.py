# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28183: one retention pass at a time holds a folder class, and an entry that is gone is no failure.

The errors both units reported on 2026-12-22T18:00Z are the ones the controls below reproduce: a file inside a run folder
that the other unit had just removed.
"""

from __future__ import annotations

import fcntl
import os
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_retention as module,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    entry,
    make_ports,
    run,
)
from tests.nodes.node_host_retention_effect.test_host_retention_evidence import (
    evidence_class,
)

pytestmark = pytest.mark.unit


def _run(tmp_path: Path, root: Path, **kwargs: object):  # type: ignore[no-untyped-def]
    row = evidence_class(root)
    row.pop("evidence_globs")
    return run(tmp_path, {"age_classes": [row]}, ports=make_ports(), **kwargs)


@pytest.mark.parametrize("dry_run", [False, True])
def test_class_held_elsewhere_is_left_to_its_holder(
    tmp_path: Path, dry_run: bool
) -> None:
    root = tmp_path / "runs"
    old = entry(root, "lane-a", days=5)
    other = os.open(root, os.O_RDONLY)
    fcntl.flock(other, fcntl.LOCK_EX)
    try:
        result = _run(tmp_path, root, dry_run=dry_run)
        assert result.errors == ()
        (totals,) = result.totals
        assert totals.kept_by_reason.get("class_held_elsewhere", 0) == (
            0 if dry_run else 1
        )
        assert old.exists()
    finally:
        os.close(other)
    # The holder has ended: the next pass does the work.
    result = _run(tmp_path, root)
    assert result.errors == ()
    assert not old.exists()


def test_the_folder_is_held_while_a_pass_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "runs"
    entry(root, "lane-a", days=5)
    seen: list[bool] = []
    remove = module._remove

    def watched(path: Path, uid: int) -> None:
        with module._held_folder(root, False) as held:
            seen.append(held)
        remove(path, uid)

    monkeypatch.setattr(module, "_remove", watched)
    assert _run(tmp_path, root).errors == ()
    assert seen == [False]


@pytest.mark.parametrize("left", [False, True])
def test_an_entry_already_gone_is_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: bool
) -> None:
    root = tmp_path / "runs"
    old = entry(root, "lane-a", days=5)

    def raced(path: Path, uid: int) -> None:
        if not left:
            shutil.rmtree(path)
        raise FileNotFoundError(2, "No such file or directory", "logging")

    monkeypatch.setattr(module, "_remove", raced)
    result = _run(tmp_path, root)
    (totals,) = result.totals
    if left:
        # Control: something of the entry is still there, so the failure is reported.
        assert old.exists()
        assert any("FileNotFoundError" in str(error) for error in result.errors)
    else:
        assert result.errors == ()
        assert totals.kept_by_reason.get("already_gone") == 1
