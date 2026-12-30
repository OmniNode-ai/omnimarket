# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28279 AC8: the newest ended code jobs are served as one list."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from omnimarket.projection.discovery import build_projection_topic_map
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.read_page import read_projection_page
from omnimarket.projection.table_reader import (
    DEFAULT_DSN_ENV,
    TableRowSource,
    build_window_query,
)
from tests.test_capability_map_real_postgres_omn20169 import _dsn, _migrated_writer

TOPIC = "onex.snapshot.projection.delegation.code-jobs.v1"
TENANT = "820272f9-4aaf-5add-a2df-0af942852ab2"
NEWEST_FIRST = (("observed_at", "DESC", None), ("correlation_id", "DESC", None))


def _exposure() -> ProjectionTableConfig:
    return build_projection_topic_map()[TOPIC]


class _Recording:
    """A row source that records what one page read asks the table for."""

    backing = "table"

    def __init__(self) -> None:
        self.asked: dict[str, Any] = {}

    async def rows(
        self, cfg: ProjectionTableConfig, **kwargs: Any
    ) -> list[dict[str, Any]]:
        self.asked = kwargs
        return []

    def unavailable(self, topic: str) -> None:
        return None

    def staleness(self, topic: str, latest: str | None) -> None:
        return None

    async def walk_origin(self, cfg: ProjectionTableConfig, **_: Any) -> None:
        return None

    async def latest_event_at(self, cfg: ProjectionTableConfig, **_: Any) -> None:
        return None


@pytest.mark.unit
def test_code_job_list_served_from_the_one_table_newest_first() -> None:
    cfg = _exposure()
    assert cfg.table == "delegation_capability_code_jobs"
    assert cfg.relation_schema == "public"
    assert set(cfg.columns) >= {
        "correlation_id",
        "model_key",
        "backend_id",
        "size_band",
        "outcome",
        "final_tests",
        "observed_at",
    }
    assert cfg.tenant_column == "tenant_id"
    assert cfg.page_selection == "order_by"
    assert cfg.order_by_spec == NEWEST_FIRST
    # The declared cursor is a served column; a read without ``since`` still ranks.
    assert cfg.cursor_column == "observed_at"
    assert cfg.cursor_column in cfg.columns
    sql = build_window_query(
        cfg,
        order_spec=cfg.order_by_spec,
        tenant_id=TENANT,
        selection="ranked",
        relation_columns=frozenset(cfg.columns),
        unique_keys=(frozenset(cfg.key_columns),),
        not_null_columns=frozenset(cfg.key_columns),
    ).sql
    assert '"tenant_id"::text = $1' in sql
    assert sql.index('"observed_at" DESC') < sql.index('"correlation_id" DESC')


@pytest.mark.unit
def test_code_job_list_served_page_ranks_the_whole_table_for_one_tenant() -> None:
    source = _Recording()
    page = asyncio.run(
        read_projection_page(
            TOPIC, topic_map={TOPIC: _exposure()}, source=source, tenant=TENANT
        )
    )
    assert page.status_code == 200
    assert source.asked["selection"] == "ranked"
    assert source.asked["order_spec"] == NEWEST_FIRST
    assert source.asked["tenant_id"] == TENANT


@pytest.mark.unit
def test_code_job_list_served_refuses_a_read_with_no_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_TENANT_ID", raising=False)
    source = _Recording()
    page = asyncio.run(
        read_projection_page(TOPIC, topic_map={TOPIC: _exposure()}, source=source)
    )
    assert page.status_code == 422
    assert not source.asked


async def _insert(
    connection: Any, tenant: str, cid: str, at: datetime, word: str | None
) -> None:
    await connection.execute(
        "INSERT INTO public.delegation_capability_code_jobs (tenant_id, "
        "correlation_id, model_key, backend_id, size_band, outcome, status, "
        "number_of_parts, observed_at, final_tests) VALUES "
        "($1, $2, 'model-a', 'backend-a', 'S', 'failed', 'checks_failed', 1, $3, $4)",
        UUID(tenant),
        cid,
        at,
        word,
    )


@pytest.mark.integration
def test_code_job_list_served_postgres_same_rows_at_every_read() -> None:
    async def scenario() -> None:
        async with _migrated_writer() as (_writer, reader):
            import asyncpg

            secret = os.environ.get("INTEGRATION_POSTGRES_PASSWORD") or os.environ.get(
                "POSTGRES_PASSWORD", ""
            )
            admin = await asyncpg.connect(
                _dsn(
                    reader.dsn.rsplit("/", 1)[1],
                    os.environ.get("INTEGRATION_POSTGRES_USER", "postgres"),
                    secret,
                )
            )
            cfg = _exposure()
            tied = datetime(2026, 10, 1, tzinfo=UTC)
            other = str(uuid4())
            count = cfg.limit * 4 + 50
            try:
                for n in range(count):
                    await _insert(admin, TENANT, f"job-{n:04d}", tied, "failed")
                await _insert(admin, TENANT, "newest", tied + timedelta(1), None)
                await _insert(admin, other, "foreign", tied + timedelta(2), "passed")
            finally:
                await admin.close()

            async def read() -> list[dict[str, Any]]:
                source = TableRowSource({DEFAULT_DSN_ENV: reader.dsn})
                try:
                    page = await read_projection_page(
                        TOPIC, topic_map={TOPIC: cfg}, source=source, tenant=TENANT
                    )
                finally:
                    await source.close()
                assert page.status_code == 200, page.body
                return page.body["rows"]

            first = await read()
            assert await read() == first
            assert len(first) == cfg.limit
            assert first[0]["correlation_id"] == "newest"
            assert first[0]["final_tests"] is None
            assert [r["correlation_id"] for r in first[1:]] == [
                f"job-{n:04d}" for n in range(count - 1, count - cfg.limit, -1)
            ]
            assert {r["tenant_id"] for r in first} == {TENANT}

            # A row with an equal time arrives between two reads: it takes its
            # place by correlation id and no other row moves against another.
            late = await asyncpg.connect(
                _dsn(
                    reader.dsn.rsplit("/", 1)[1],
                    os.environ.get("INTEGRATION_POSTGRES_USER", "postgres"),
                    secret,
                )
            )
            try:
                await _insert(late, TENANT, "job-9999", tied, "passed")
            finally:
                await late.close()
            third = await read()
            assert third == await read()
            assert third[0] == first[0]
            assert third[1]["correlation_id"] == "job-9999"
            assert third[2:] == first[1:-1]

    asyncio.run(scenario())
