# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28183: a transcript that grows while the file retention runs does not fail it, and what it cites is kept.

On 2026-12-22 the daily run ended with "reference readers changed during retention" on both hosts that carry it.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pytest

from omnimarket.nodes.node_retention_cleanup.handlers import (
    handler_file_retention as module,
)
from omnimarket.nodes.node_retention_cleanup.handlers import (
    handler_retention_references as references,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionEntry,
    FileRetentionRequest,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_references import (
    ModelRetentionReferencesRequest,
)

pytestmark = pytest.mark.unit
NOW = dt.datetime(2026, 12, 22, 9, tzinfo=dt.UTC)


def _old(root: Path, *names: str) -> list[Path]:
    root.mkdir()
    files = [root / name for name in names]
    stamp = (NOW - dt.timedelta(days=30)).timestamp()
    for file in files:
        file.write_text(file.name)
        os.utime(file, (stamp, stamp))
    return files


def test_a_reader_grew_during_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, third = _old(
        tmp_path / "detail", "row-1.txt", "row-2.txt", "row-3.txt"
    )
    reader = tmp_path / "session.jsonl"
    reader.write_text("start\n")
    remove = module._remove_verified

    def growing(unit: module._Unit, snapshots: object) -> object:
        # The session goes on while the run removes its first file, and names the second one.
        with reader.open("a") as out:
            out.write(f"detail={second}\n")
        return remove(unit, snapshots)  # type: ignore[arg-type]

    monkeypatch.setattr(module, "_remove_verified", growing)
    result = module.NodeFileRetention().handle(
        FileRetentionRequest(
            entries=[
                FileRetentionEntry(
                    name="ledger-detail",
                    path=str(tmp_path / "detail"),
                    keep_days=7,
                    action="delete",
                    readers=["test"],
                    reference_paths=(str(reader),),
                )
            ],
            now=NOW,
            host="host",
        )
    )
    (item,) = result.items
    assert (item.status, item.error) == ("ok", "")
    assert not first.exists()
    assert second.exists()
    assert not third.exists()
    assert (item.units_removed, item.units_referenced) == (2, 1)


def _cited(
    reader: Path, before: str, after: str, *, replace: bool = False
) -> frozenset[str]:
    reader.write_text(before)
    request = ModelRetentionReferencesRequest(
        patterns=(str(reader),), names=("row-1.txt", "row-2.txt")
    )
    seen = references.HandlerRetentionReferences().handle(request).snapshot
    if replace:
        reader.unlink()
        reader.write_text(after)
    else:
        with reader.open("a") as out:
            out.write(after)
    return (
        references.HandlerRetentionReferences()
        .handle(request.model_copy(update={"expected_snapshot": seen}))
        .cited_names
    )


def test_a_reader_grew_by_the_second_half_of_a_name(tmp_path: Path) -> None:
    assert _cited(tmp_path / "a.jsonl", "detail=row-", "2.txt\n") == {"row-2.txt"}


def test_a_reader_grew_and_only_the_new_part_of_a_log_is_read(tmp_path: Path) -> None:
    long = "x" * 200
    cited = _cited(tmp_path / "a.jsonl", f"row-1.txt {long}", " row-2.txt")
    assert cited == {"row-2.txt"}


def test_a_reader_grew_because_it_was_written_again(tmp_path: Path) -> None:
    # The new file often gets the old one's inode, so a longer report must be read from its start.
    after = "row-1.txt " + "y" * 400
    cited = _cited(tmp_path / "report.md", "z" * 100, after, replace=True)
    assert cited == {"row-1.txt"}
