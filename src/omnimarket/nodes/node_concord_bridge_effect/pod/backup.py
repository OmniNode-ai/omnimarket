#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Copy the Concord database to the backup volume, check the copy, and keep the newest ones.

``once`` takes one copy and exits; without it the copy repeats at the declared interval. SQLite's online backup is used,
so a store being written is copied whole. Standard library only: the file runs by path inside the pod, and every setting
comes from the ``backup.json`` the node renders beside this file.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


def backup(database: Path, directory: Path, keep: int) -> str:
    """One checked copy; the line that says what it holds. A copy that fails its check never takes a ``.db`` name."""
    directory.mkdir(parents=True, exist_ok=True)
    name = f"concord-{datetime.now(UTC).strftime('%Y-%m-%dT%H-%M-%S-%fZ')}.db"
    partial = directory / f"{name}.partial"
    with (
        closing(sqlite3.connect(f"file:{database}?mode=rw", uri=True)) as source,
        closing(sqlite3.connect(partial)) as copy,
    ):
        source.backup(copy)
    with closing(sqlite3.connect(partial)) as copy:
        verdict = copy.execute("PRAGMA integrity_check").fetchone()[0]
        messages = copy.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0]
        copy.execute("PRAGMA journal_mode = DELETE")
    if verdict != "ok":
        raise RuntimeError(f"the copy failed its integrity check: {verdict}")
    partial.replace(directory / name)
    copies = sorted(directory.glob("*.db"))
    for old in copies[:-keep]:
        old.unlink()
    return f"backup {name} integrity={verdict} messages={messages} kept={min(len(copies), keep)}"


def main(argv: list[str]) -> int:
    settings = json.loads(
        Path(__file__).with_name("backup.json").read_text(encoding="utf-8")
    )
    database, directory = Path(settings["database"]), Path(settings["directory"])
    while True:
        try:
            sys.stdout.write(backup(database, directory, settings["keep"]) + "\n")
            sys.stdout.flush()
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            sys.stderr.write(f"backup failed: {exc}\n")
            if argv == ["once"]:
                return 1
        if argv == ["once"]:
            return 0
        time.sleep(settings["interval_seconds"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
