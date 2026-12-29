# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28279 AC3: code jobs are counted per served model and size band."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml

from omnimarket.models.model_code_job import EnumCodeFit
from omnimarket.models.model_code_job_event import (
    EnumCodeJobEnd,
    ModelCodeJobEnded,
)
from omnimarket.models.model_delegated_code_edit import EnumCodeEditStatus
from omnimarket.nodes.contract_topics import code_job_topic
from omnimarket.nodes.node_projection_delegation_capability_map.handlers import (
    HandlerDelegationCapabilityMapWriter,
)

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_delegation_capability_map"
)

_STATUS = {
    EnumCodeJobEnd.PASSED: EnumCodeEditStatus.ACCEPTED,
    EnumCodeJobEnd.FAILED: EnumCodeEditStatus.CHECKS_FAILED,
    EnumCodeJobEnd.CUT_OFF: EnumCodeEditStatus.CUT_OFF,
}


class _Store:
    """Adapter double that keeps the code job table's key and its counting read."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(
        self, query: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        assert tenant == str(params[0])
        assert isinstance(params[0], UUID)
        if "INSERT INTO public.delegation_capability_code_jobs" in query:
            assert "ON CONFLICT (tenant_id, correlation_id) DO NOTHING" in query
            columns = query.split("(", 1)[1].split(")", 1)[0].split(",")
            row = dict(zip([c.strip() for c in columns], params, strict=True))
            key = (str(row["tenant_id"]), row["correlation_id"])
            if key in self.rows:
                return []
            self.rows[key] = row
            return [{"correlation_id": row["correlation_id"]}]
        assert "FROM public.delegation_capability_code_jobs" in query
        if "correlation_id = $2" in query:
            return [self.rows[(str(params[0]), params[1])]]
        _, model_key, size_band = params
        cell = [
            r
            for r in self.rows.values()
            if (r["model_key"], r["size_band"]) == (model_key, size_band)
        ]
        return [{e.value: sum(r["outcome"] == e.value for r in cell) for e in _STATUS}]


def _writer() -> tuple[HandlerDelegationCapabilityMapWriter, _Store]:
    writer = HandlerDelegationCapabilityMapWriter()
    store = _Store()
    writer.__dict__["_db"] = store
    return writer, store


def _delivery(
    correlation_id: str,
    end: EnumCodeJobEnd,
    *,
    size: int | None = 100,
    model: str = "model-a",
) -> dict[str, Any]:
    event = ModelCodeJobEnded(
        correlation_id=correlation_id,
        observed_at=datetime(2026, 10, 1, tzinfo=UTC),
        size_of_work=size,
        limit_used="unknown",
        fit=EnumCodeFit.LIMIT_UNKNOWN,
        number_of_parts=1,
        model_key=model,
        backend_id="backend-a" if model else "",
        parent_tests="passed" if end is EnumCodeJobEnd.PASSED else "failed",
        end=end,
        status=_STATUS[end],
    )
    return event.model_dump(mode="json") | {"_topic": code_job_topic("ended")}


def test_code_job_size_band_counts_each_end_per_model_and_band() -> None:
    writer, _ = _writer()
    for cid, end in (
        ("a", EnumCodeJobEnd.PASSED),
        ("b", EnumCodeJobEnd.FAILED),
        ("c", EnumCodeJobEnd.CUT_OFF),
        ("d", EnumCodeJobEnd.CUT_OFF),
    ):
        result = writer.handle(_delivery(cid, end))
    assert result["model_key"] == "model-a"
    assert result["size_band"] == "S"
    assert result["counts"] == {"passed": 1, "failed": 1, "cut_off": 2}

    large = writer.handle(_delivery("e", EnumCodeJobEnd.PASSED, size=20000))
    assert large["size_band"] == "L"
    assert large["counts"] == {"passed": 1, "failed": 0, "cut_off": 0}

    other = writer.handle(_delivery("f", EnumCodeJobEnd.PASSED, model="model-b"))
    assert other["counts"] == {"passed": 1, "failed": 0, "cut_off": 0}


def test_code_job_size_band_same_event_twice_changes_no_count() -> None:
    writer, store = _writer()
    delivery = _delivery("a", EnumCodeJobEnd.CUT_OFF)
    first = writer.handle(delivery)
    again = writer.handle(delivery)
    assert (first["rows_upserted"], again["rows_upserted"]) == (1, 0)
    assert again["rows_handled"] == 1
    assert (
        again["counts"]
        == first["counts"]
        == {
            "passed": 0,
            "failed": 0,
            "cut_off": 1,
        }
    )
    assert len(store.rows) == 1


@pytest.mark.parametrize(
    ("size", "band"), [(4000, "S"), (4001, "M"), (16001, "L"), (None, "unknown")]
)
def test_code_job_size_band_edges(size: int | None, band: str) -> None:
    writer, _ = _writer()
    result = writer.handle(_delivery("a", EnumCodeJobEnd.PASSED, size=size, model=""))
    assert (result["size_band"], result["model_key"]) == (band, "unknown")


def test_code_job_size_band_contract_subscribes_the_ended_event() -> None:
    writer, _ = _writer()
    assert code_job_topic("ended") in writer.subscribe_topics
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text())
    tables = {t["name"]: t for t in contract["db_io"]["db_tables"]}
    table = tables["delegation_capability_code_jobs"]
    migration = (_NODE / "migrations" / table["migration"]).read_text()
    assert "PRIMARY KEY (tenant_id, correlation_id)" in migration
    assert "ENABLE ROW LEVEL SECURITY" in migration


class _SqliteStore:
    """Store executing the real query strings unchanged on sqlite3."""

    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:")
        self._conn.execute("ATTACH DATABASE ':memory:' AS public")
        self._conn.execute(
            """
            CREATE TABLE public.delegation_capability_code_jobs (
                tenant_id TEXT NOT NULL,
                correlation_id TEXT NOT NULL,
                model_key TEXT NOT NULL,
                backend_id TEXT NOT NULL,
                size_band TEXT NOT NULL,
                outcome TEXT NOT NULL,
                status TEXT NOT NULL,
                size_of_work INTEGER,
                limit_used INTEGER,
                number_of_parts INTEGER NOT NULL,
                observed_at TEXT NOT NULL,
                final_tests TEXT CHECK (final_tests IN ('passed', 'failed', 'no_result')),
                PRIMARY KEY (tenant_id, correlation_id)
            )
            """
        )
        self._conn.commit()

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        # The handler closes after each delivery; keep the in-memory
        # database alive so later deliveries see earlier rows.
        return None

    async def execute(
        self, query: str, *params: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        bound = {
            str(index + 1): str(param) if isinstance(param, (UUID, datetime)) else param
            for index, param in enumerate(params)
        }
        cursor = self._conn.execute(query, bound)
        rows = cursor.fetchall()
        if cursor.description is not None:
            columns = [column[0] for column in cursor.description]
            result = [dict(zip(columns, row, strict=True)) for row in rows]
        else:
            result = []
        self._conn.commit()
        return result


def test_code_job_size_band_real_count_sql_per_model_band_and_end() -> None:
    writer = HandlerDelegationCapabilityMapWriter()
    store = _SqliteStore()
    writer.__dict__["_db"] = store

    edge = _delivery("edge", EnumCodeJobEnd.PASSED, size=16000)
    first = writer.handle(edge)
    assert first["size_band"] == "M"

    writer.handle(_delivery("f1", EnumCodeJobEnd.FAILED, size=5000))
    writer.handle(_delivery("f2", EnumCodeJobEnd.FAILED, size=5000))
    writer.handle(_delivery("c1", EnumCodeJobEnd.CUT_OFF, size=5000))
    writer.handle(_delivery("c2", EnumCodeJobEnd.CUT_OFF, size=5000))
    writer.handle(_delivery("c3", EnumCodeJobEnd.CUT_OFF, size=5000))
    writer.handle(
        _delivery("other-model", EnumCodeJobEnd.PASSED, size=5000, model="model-b")
    )
    writer.handle(_delivery("other-band", EnumCodeJobEnd.PASSED, size=100))

    again = writer.handle(edge)
    assert again["size_band"] == "M"
    assert again["model_key"] == "model-a"
    assert again["rows_upserted"] == 0
    assert again["counts"] == {"passed": 1, "failed": 2, "cut_off": 3}
