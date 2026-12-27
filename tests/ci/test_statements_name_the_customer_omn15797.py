# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-15797 AC1 -- statements on tables without row security name the customer.

Two parts. The first pins the statement rule of
``node_rls_read_tenant_seam_check_effect``: it flags the known shapes, the live
tree holds nothing outside the open register, and the register cannot grow. The
second holds two customers against the open statements this repository can run
and records what each does today. Those assertions describe a defect: when a
statement is repaired its test turns red and is rewritten to assert the refusal,
and its register entry is deleted.

The two-customer tests run the real store methods over an in-memory table that
applies the statement's own ``column = $n`` predicates. They do not measure
PostgreSQL, and they do not measure whether a customer can reach a statement.
The three statements of the gateway API are tested beside their source.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from omnibase_infra.runtime.state_io.state_store_adapter import StateStoreAdapter

from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.store_postgres import (
    PostgresGatewayTerminalStore,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_terminal_update import (
    ModelTerminalUpdate,
)
from omnimarket.nodes.node_rls_read_tenant_seam_check_effect.handlers import (
    handler_rls_read_tenant_seam_check as check,
)
from omnimarket.nodes.node_rls_read_tenant_seam_check_effect.models.model_rls_read_tenant_seam_check import (
    ModelRlsReadTenantSeamCheckRequest,
)

pytestmark = pytest.mark.unit

CUSTOMER_A = "11111111-1111-1111-1111-111111111111"
CUSTOMER_B = "22222222-2222-2222-2222-222222222222"
SHARED_ID = "33333333-3333-3333-3333-333333333333"

_ADAPTER = ("omnibase_infra", "runtime/state_io/state_store_adapter.py")
_LOOKUP = (
    "omnimarket",
    "nodes/node_gateway_workflow_terminal_effect/handlers/store_postgres.py",
    "SQL_LOOKUP_BY_CORRELATION",
    "SELECT",
    "gateway_workflows",
)
_API = "docker/onex-api/"
_REPO = Path(__file__).resolve().parents[2]
_CONSUMER = _API + "workflow_terminal_consumer.py"

#: The seven statements the ticket's report named.
SEVEN: tuple[check.StatementKey, ...] = (
    (
        "gateway_api",
        _CONSUMER,
        "apply_delegation_terminal",
        "UPDATE",
        "gateway_workflows",
    ),
    (
        "gateway_api",
        _CONSUMER,
        "apply_workflow_terminal_generic",
        "UPDATE",
        "gateway_workflows",
    ),
    (
        "gateway_api",
        _API + "gateway_session_store.py",
        "_UPSERT_SESSION_SQL",
        "INSERT",
        "gateway_sessions",
    ),
    _LOOKUP,
    (*_ADAPTER, "load", "SELECT", "{self._table}"),
    (*_ADAPTER, "seed", "INSERT", "{self._table}"),
    (*_ADAPTER, "cas_update", "UPDATE", "{self._table}"),
)

_KNOWN_CASE = """
LOOKUP = "SELECT id FROM public.runs WHERE correlation_id = $1 FOR UPDATE"
NAMED = "SELECT id FROM public.runs WHERE tenant_id = $1 AND correlation_id = $2"
UPSERT = (
    "INSERT INTO runs (id, tenant_id) VALUES ($1, $2) "
    "ON CONFLICT (id) DO UPDATE SET tenant_id = EXCLUDED.tenant_id"
)
MOVES = "UPDATE runs SET tenant_id = $1 WHERE id = $2"
"""


def _tree(tmp_path: Path) -> dict[str, Path]:
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "0001.sql").write_text(
        "CREATE TABLE IF NOT EXISTS public.runs (id uuid, tenant_id uuid);\n"
    )
    (tmp_path / "store.py").write_text(_KNOWN_CASE)
    return {"fixture": tmp_path}


def test_the_known_case_is_flagged(tmp_path: Path) -> None:
    """A lookup by correlation id, an upsert by id and an update that sets the
    customer are flagged; the statement that names the customer is not."""
    found = check.unnamed_statements(_tree(tmp_path))

    assert sorted(key[2] for key in found) == ["LOOKUP", "MOVES", "UPSERT"]


def test_a_row_secured_table_is_left_to_the_other_rule(tmp_path: Path) -> None:
    roots = _tree(tmp_path)
    (tmp_path / "migrations" / "0002.sql").write_text(
        "ALTER TABLE public.runs ENABLE ROW LEVEL SECURITY;\n"
    )

    assert not check.unnamed_statements(roots)


def test_live_tree_holds_nothing_outside_the_register() -> None:
    """The gate as CI runs it: this repository and the installed package."""
    result = check.HandlerRlsReadTenantSeamCheck().handle(
        ModelRlsReadTenantSeamCheckRequest(repo_root=str(_REPO))
    )

    assert (result.new, result.stale) == ((), ())
    assert result.not_read == ("gateway_api",)


def test_a_new_statement_and_a_repaired_one_both_fail() -> None:
    new_key = ("omnimarket", "nodes/x.py", "read", "SELECT", "gateway_workflows")

    new, stale = check.statement_problems(
        check.Counter({new_key: 1}),
        {"omnimarket"},
        frozenset({"gateway_workflows"}),
        check.load_policy(),
    )

    assert new == [" | ".join(new_key)]
    assert " | ".join(_LOOKUP) in stale


def test_the_seven_are_registered_open_with_an_owner() -> None:
    registered = {row.key: row for row in check.load_policy().open_statements}

    for key in SEVEN:
        assert registered[key].count == 1


def test_the_register_only_shrinks() -> None:
    """Lower these two numbers with each repair. Raising one is adding a defect."""
    rows = check.load_policy().open_statements

    assert len(rows) <= 51
    assert sum(row.count for row in rows) <= 58


# ---------------------------------------------------------------------------
# Two customers
# ---------------------------------------------------------------------------


class _TwoCustomerTable:
    """Rows of two customers; applies a statement's ``column = $n`` predicates."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def _matching(self, sql: str, args: Sequence[Any]) -> list[dict[str, Any]]:
        where = sql.split("WHERE", 1)[1]
        wanted = [
            (column, args[int(n) - 1])
            for column, n in re.findall(r"(\w+) = \$(\d+)", where)
        ]
        assert wanted, sql
        return [r for r in self.rows if all(str(r[c]) == str(v) for c, v in wanted)]

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if sql.startswith("UPDATE"):
            changed = self._matching(sql, args)
            for row in changed:
                row["status"] = args[2]
            return changed
        return self._matching(sql, args)

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        if sql.startswith("INSERT"):
            if any(r["correlation_id"] == args[0] for r in self.rows):
                return None
            self.rows.append({"correlation_id": args[0], "tenant_id": args[1]})
            return self.rows[-1]
        matched = self._matching(sql, args)
        return matched[0] if matched else None

    async def execute(self, sql: str, *args: Any) -> str:
        changed = self._matching(sql, args)
        for row in changed:
            row["payload_json"], row["tenant_id"] = args[0], args[3]
        return f"UPDATE {len(changed)}"

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[_TwoCustomerTable]:
        yield self

    transaction = acquire


def _adapter(table: _TwoCustomerTable) -> StateStoreAdapter:
    async def factory(*_args: Any, **_kwargs: Any) -> Any:
        return table

    return StateStoreAdapter(
        "postgresql://unused", table="delegation_workflow_state", pool_factory=factory
    )


def _state_row() -> dict[str, Any]:
    return {
        "correlation_id": SHARED_ID,
        "tenant_id": CUSTOMER_A,
        "payload_json": '{"owner": "a"}',
        "version": 1,
    }


async def test_lookup_without_a_customer_reaches_the_only_customers_row() -> None:
    """A terminal that names no customer closes customer A's run; customer B's
    run under another correlation id is left alone."""
    rows = [
        {
            "workflow_id": UUID(int=number),
            "tenant_id": UUID(customer),
            "correlation_id": correlation,
            "status": "running",
        }
        for number, customer, correlation in (
            (1, CUSTOMER_A, UUID(SHARED_ID)),
            (2, CUSTOMER_B, UUID(int=9)),
        )
    ]
    table = _TwoCustomerTable(rows)
    update = ModelTerminalUpdate(
        correlation_id=UUID(SHARED_ID),
        tenant_id=None,
        status="failed",
        model_used="",
        total_tokens=0,
        latency_ms=0,
        rule_evaluations=[],
    )

    _outcome, workflow_id = await PostgresGatewayTerminalStore(table).apply_terminal(
        update
    )

    assert workflow_id == UUID(int=1)
    assert [r["status"] for r in rows] == ["failed", "running"]


async def test_load_hands_one_customers_state_to_any_caller() -> None:
    """``load`` takes no customer, so customer B asking by the id gets A's row."""
    loaded = await _adapter(_TwoCustomerTable([_state_row()])).load(SHARED_ID)

    assert loaded == ('{"owner": "a"}', 1)


async def test_seed_of_one_customer_is_blocked_by_anothers_row() -> None:
    table = _TwoCustomerTable([_state_row()])

    seeded = await _adapter(table).seed(
        SHARED_ID,
        tenant_id=CUSTOMER_B,
        state="pending",
        in_flight=True,
        payload_json="{}",
    )

    assert seeded is False
    assert [r["tenant_id"] for r in table.rows] == [CUSTOMER_A]


async def test_update_by_one_customer_moves_anothers_row() -> None:
    table = _TwoCustomerTable([_state_row()])

    changed = await _adapter(table).cas_update(
        SHARED_ID,
        tenant_id=CUSTOMER_B,
        state="done",
        in_flight=False,
        payload_json='{"owner": "b"}',
        expected_version=1,
    )

    assert changed == 1
    assert table.rows[0]["tenant_id"] == CUSTOMER_B
    assert table.rows[0]["payload_json"] == '{"owner": "b"}'
