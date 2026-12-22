# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's settings and its SQLite shadow store: one row per record key.

The row is the terminal and nothing else (no clock of this host), so a replay of the topic rebuilds identical rows.
The terminal's ``emitted_at`` is the order: a redelivery or an older terminal is refused in the conflict arm's WHERE.
The settings are the injected settings store's record; with no record they are the model's defaults, which the contract declares.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.ci_red_shadow import ModelCiRedShadowRecord
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReportOverlay,
)

NODE_NAME = "node_ci_red_shadow_report_effect"

_DDL = """
CREATE TABLE IF NOT EXISTS ci_red_shadow_records (
    record_key TEXT PRIMARY KEY,
    emitted_at TEXT NOT NULL,
    record     TEXT NOT NULL
)
"""

_UPSERT = """
INSERT INTO ci_red_shadow_records (record_key, emitted_at, record) VALUES (?, ?, ?)
ON CONFLICT (record_key) DO UPDATE SET emitted_at = excluded.emitted_at, record = excluded.record
WHERE excluded.emitted_at > ci_red_shadow_records.emitted_at
"""


def load_overlay() -> ModelCiRedShadowReportOverlay:
    return load_store_setting(
        NODE_NAME,
        ModelCiRedShadowReportOverlay,
        default=ModelCiRedShadowReportOverlay(),
    )


@contextmanager
def _store() -> Iterator[sqlite3.Connection]:
    path = Path(load_overlay().projection_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.execute(_DDL)
            yield conn
    finally:
        conn.close()


def upsert_record(record: ModelCiRedShadowRecord) -> bool:
    """Write the row; False when the stored row is as new or newer."""
    # One UTC, fixed-width form, so the text comparison in the WHERE is the time comparison.
    order = record.emitted_at.astimezone(UTC).isoformat(timespec="microseconds")
    with _store() as conn:
        cursor = conn.execute(
            _UPSERT, (record.record_key, order, record.model_dump_json())
        )
        return cursor.rowcount == 1


def read_records() -> tuple[ModelCiRedShadowRecord, ...]:
    with _store() as conn:
        stored = conn.execute(
            "SELECT record FROM ci_red_shadow_records ORDER BY record_key"
        ).fetchall()
    return tuple(ModelCiRedShadowRecord.model_validate_json(r[0]) for r in stored)
