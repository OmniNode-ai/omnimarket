# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's SQLite shadow projection: one row per record key.

The row is the terminal and nothing else (no clock of this host), so a replay of the topic rebuilds identical rows.
The terminal's ``emitted_at`` is the order: a redelivery or an older terminal is refused in the conflict arm's WHERE.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path

from omnimarket.models.ci_red_shadow import ModelCiRedShadowRecord
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowProjected,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.shadow_store import (
    RECORDS_DDL,
    load_overlay,
)

_UPSERT = """
INSERT INTO ci_red_shadow_records (record_key, emitted_at, record) VALUES (?, ?, ?)
ON CONFLICT (record_key) DO UPDATE SET emitted_at = excluded.emitted_at, record = excluded.record
WHERE excluded.emitted_at > ci_red_shadow_records.emitted_at
"""


@contextmanager
def _store() -> Iterator[sqlite3.Connection]:
    path = Path(load_overlay().projection_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.execute(RECORDS_DDL)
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


class HandlerCiRedShadowProjection:
    def handle(self, request: ModelCiRedShadowRecord) -> ModelCiRedShadowProjected:
        return ModelCiRedShadowProjected(
            record_key=request.record_key, applied=upsert_record(request)
        )
