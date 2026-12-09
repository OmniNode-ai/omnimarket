# SPDX-FileCopyrightText: 2026 Andrey Zaynulin
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Preserve live SQLite connections across another caller's open and close."""

from __future__ import annotations

import fcntl
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

import pytest

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.sqlite_connection_adapter import (
    open_store,
)

pytestmark = pytest.mark.unit
STAMP = "2026-11-30T15:00:00Z"


def _overlay(directory: Path) -> ModelAgentPerformanceReviewStoreOverlay:
    return ModelAgentPerformanceReviewStoreOverlay(
        data_dir=directory, sqlite_busy_timeout_ms=3000
    )


def _sqlite_lock_is_held(database: Path) -> bool:
    with database.open("r+b") as handle:
        try:
            fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def test_same_process_store_close_preserves_sqlite_lock(tmp_path: Path) -> None:
    database = tmp_path / "agent_performance_review.sqlite"
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as probe:
        with open_store(_overlay(tmp_path), STAMP):
            assert probe.submit(_sqlite_lock_is_held, database).result(timeout=10)
            with open_store(_overlay(tmp_path), STAMP):
                assert probe.submit(_sqlite_lock_is_held, database).result(timeout=10)
            assert probe.submit(_sqlite_lock_is_held, database).result(timeout=10)
        assert not probe.submit(_sqlite_lock_is_held, database).result(timeout=10)


def _read_metadata(directory: Path) -> str:
    with open_store(_overlay(directory), STAMP) as db:
        return str(
            db.execute(
                "SELECT value FROM runtime_metadata WHERE key='example'"
            ).fetchone()[0]
        )


def test_other_process_close_preserves_wal_and_later_write(tmp_path: Path) -> None:
    with open_store(_overlay(tmp_path), STAMP) as writer:
        writer.execute(
            "INSERT INTO runtime_metadata (key, value) VALUES ('example', 'before')"
        )
        with ProcessPoolExecutor(
            max_workers=1, mp_context=get_context("spawn")
        ) as peer:
            assert peer.submit(_read_metadata, tmp_path).result(timeout=10) == "before"
        assert (tmp_path / "agent_performance_review.sqlite-wal").is_file()
        writer.execute("UPDATE runtime_metadata SET value='after' WHERE key='example'")
        with ProcessPoolExecutor(
            max_workers=1, mp_context=get_context("spawn")
        ) as reader:
            assert reader.submit(_read_metadata, tmp_path).result(timeout=10) == "after"
