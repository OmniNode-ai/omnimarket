# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored query for open runs reads the rows the loop writes (OMN-28637).

The query runs itself against a throwaway database of a real PostgreSQL: the
``INTEGRATION_POSTGRES_*`` server when configured, else a disposable native cluster.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_function_generation_open_run_read_effect.handlers import (
    handler_function_generation_open_run_read as reader_module,
)
from tests.nodes.node_function_generation_orchestrator.loop_bus import LoopBus
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    RUN_ID,
    run_request,
)
from tests.test_omn20613_budget_state_atomic_real_postgres import local_dsn

pytestmark = pytest.mark.integration

__all__ = ["local_dsn"]

_DSN_VARIABLE = "OMN28637_OPEN_RUNS_DSN"


def _with_database(dsn: str, database: str) -> str:
    base, _, query = dsn.partition("?")
    head, _, _old = base.rpartition("/")
    return f"{head}/{database}" + (f"?{query}" if query else "")


@pytest.fixture
def stored_runs(local_dsn: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A database of its own, holding the state rows of one open run."""
    name = f"omn28637_{uuid4().hex[:16]}"
    bus = LoopBus()
    bus.deliver(run_request())
    database_dsn = _with_database(local_dsn, name)

    async def _setup() -> None:
        admin = await asyncpg.connect(local_dsn)
        await admin.execute(f"CREATE DATABASE {name}")
        await admin.close()
        connection = await asyncpg.connect(database_dsn)
        await connection.execute(
            "CREATE TABLE public.function_generation_workflow_state "
            "(job_key text PRIMARY KEY, state text NOT NULL, payload jsonb NOT NULL)"
        )
        for key, row in bus.rows.items():
            await connection.execute(
                "INSERT INTO public.function_generation_workflow_state "
                "VALUES ($1, $2, $3::jsonb)",
                key,
                json.loads(row)["state"],
                row,
            )
        await connection.close()

    async def _drop() -> None:
        admin = await asyncpg.connect(local_dsn)
        await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        await admin.close()

    asyncio.run(_setup())
    monkeypatch.setenv(_DSN_VARIABLE, database_dsn)
    try:
        yield f"env:{_DSN_VARIABLE}"
    finally:
        asyncio.run(_drop())


async def test_the_stored_query_names_the_run_of_an_open_row(stored_runs: str) -> None:
    rows = await reader_module.read_page(stored_runs, "", 50)

    opened = [r.run_id for r in rows if r.state == "OPEN" and r.run_id]
    assert str(RUN_ID) in opened, "the stored query did not name the open run"


async def test_single_pass_query_reads_only_its_own_key(stored_runs: str) -> None:
    from omnimarket.models.function_generation import job_key_of

    key = job_key_of(RUN_ID)
    row = await reader_module.read_run(stored_runs, key)
    assert row is not None
    assert row.job_key == key
    assert row.run is not None
    assert row.run.run_id == RUN_ID
    assert row.run.contract.digest() == row.run.contract_hash
    assert await reader_module.read_run(stored_runs, "absent") is None
