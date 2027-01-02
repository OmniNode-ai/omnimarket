# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A temp pass keeps whole a folder that holds a database file or a restore-like name, and counts each kind.

Every file below is made up. The pass judges names only: it opens none of them.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from omnimarket.nodes.node_temp_retention_effect.handlers import (
    handler_temp_retention as handler,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention import (
    ModelRetentionPass,
    ModelRetentionWindows,
    ModelTempRetentionHost,
    ModelTempRoot,
)

pytestmark = pytest.mark.unit

LATER = 24 * 3600.0
# A word list that matches none of the fixtures: the kinds below hold whatever the stored list says.
OTHER_WORDS = ("made-up-word",)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    made = tmp_path / "tmp"
    made.mkdir()
    return made


def make(root: Path, relative: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("made up\n")
    return path


def run(root: Path, words: tuple[str, ...] = OTHER_WORDS) -> ModelRetentionPass:
    row = ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=ModelRetentionWindows(
            retain_hours=12, pressure_percent=80, pressure_retain_hours=2
        ),
        temp_roots=(ModelTempRoot(path=str(root)),),
    )
    return handler.run_pass(
        row,
        handler.load_bounds(),
        now=time.time() + LATER,
        uid=os.getuid(),
        references=handler.ProcessReferences,
        used_percent=lambda _path: 10.0,
        sensitive_words=words,
    )


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("PG_VERSION", "postgres data"),
        ("pg_control", "postgres data"),
        ("schema.sql", "sql or dump file"),
        ("all.SQL.gz", "sql or dump file"),
        ("members.dump", "sql or dump file"),
        ("events.sqlite", "sqlite or db file"),
        ("events.sqlite3", "sqlite or db file"),
        ("state.db", "sqlite or db file"),
        ("state.db-wal", "sqlite or db file"),
        ("dump.rdb", "other database file"),
        ("appendonly.aof", "other database file"),
        ("facts.duckdb", "other database file"),
        ("data.mdb", "other database file"),
        ("000003.ldb", "other database file"),
        ("000004.sst", "other database file"),
        ("ibdata1", "other database file"),
        ("t.ibd", "other database file"),
        ("WiredTiger.wt", "other database file"),
        ("keep-this", "restore-like name"),
        ("Archive-0101", "restore-like name"),
        ("frozen-copy", "restore-like name"),
        ("snapshot-2", "restore-like name"),
        ("set-aside", "restore-like name"),
    ],
)
def test_a_folder_holding_such_a_name_at_depth_is_kept_whole(
    root: Path, name: str, category: str
) -> None:
    make(root, f"job/a/b/c/d/{name}")
    make(root, "job/unrelated.txt")
    make(root, "plain/notes.txt")

    result = run(root)

    assert result.removed == (str(root / "plain"),)
    assert result.kept_reasons == {category: 1}
    assert result.kept_named[0].reason.startswith(f"{category}: ")
    assert result.kept_named[0].reason.endswith("(a name inside)")
    assert (root / "job/a/b/c/d" / name).is_file()
    assert (root / "job/unrelated.txt").is_file()


def test_the_entry_itself_is_kept_by_its_own_name(root: Path) -> None:
    make(root, "members.dump")

    result = run(root)

    assert result.removed == ()
    assert result.kept_named[0].reason.endswith("(own name)")


def test_each_kind_is_counted_once_per_entry(root: Path) -> None:
    make(root, "pg1/data/PG_VERSION")
    make(root, "pg1/data/seed.sql")
    make(root, "pg2/PG_VERSION")
    make(root, "sql1/x/seed.sql")
    make(root, "lite1/x.sqlite")
    make(root, "kept1/keep/notes")
    make(root, "word1/made-up-word")

    result = run(root)

    assert result.removed == ()
    assert result.kept_reasons == {
        "postgres data": 2,
        "sql or dump file": 1,
        "sqlite or db file": 1,
        "restore-like name": 1,
        "sensitive name": 1,
    }


def test_the_data_kind_is_named_before_a_word_of_the_list(root: Path) -> None:
    make(root, "job/a-backup/notes")
    make(root, "job/z/PG_VERSION")

    result = run(root, words=("backup",))

    assert result.kept_reasons == {"postgres data": 1}


def test_a_database_file_written_before_removal_keeps_the_entry(root: Path) -> None:
    make(root, "job/notes")
    reads = 0

    def references() -> handler.ProcessReferences:
        nonlocal reads
        reads += 1
        if reads == 2:
            make(root, "job/late/PG_VERSION")
        return handler.ProcessReferences()

    row = ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=ModelRetentionWindows(
            retain_hours=12, pressure_percent=80, pressure_retain_hours=2
        ),
        temp_roots=(ModelTempRoot(path=str(root)),),
    )
    result = handler.run_pass(
        row,
        handler.load_bounds(),
        now=time.time() + LATER,
        uid=os.getuid(),
        references=references,
        used_percent=lambda _path: 10.0,
        sensitive_words=OTHER_WORDS,
    )

    assert result.removed == ()
    assert (root / "job/late/PG_VERSION").is_file()
