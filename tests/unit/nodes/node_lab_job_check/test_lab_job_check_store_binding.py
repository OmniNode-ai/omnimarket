# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check store opens each read on the address of the binding its contract declares (OMN-28167)."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_lab_job_check_effect.handlers.postgres_lab_job_check_store import (
    PostgresLabJobCheckStore,
)
from tests.helpers.lab_job_check_fakes import FakeConnection, FakePool

pytestmark = pytest.mark.unit

_INTERNAL = "postgresql://internal.invalid/db"
_HOOKS = "postgresql://hooks.invalid/db"
_SINCE = datetime(2026, 10, 5, 4, 0, tzinfo=UTC)
_UNTIL = datetime(2026, 10, 5, 5, 0, tzinfo=UTC)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Every address the adapter is opened on, with the statements run on it."""
    logs: dict[str, list[str]] = {}

    async def connect(self: AsyncpgAdapter) -> None:
        if not self.dsn:
            raise RuntimeError("no address")
        conn = FakeConnection(
            logs.setdefault(self.dsn, []),
            {
                "set_config": [],
                "lab_job_state": [],
                "MAX(occurred_at) AS last_event_at": [
                    {"last_event_at": None, "event_count": 0}
                ],
            },
        )
        self.__dict__["_pool"] = FakePool(conn)

    monkeypatch.setattr(AsyncpgAdapter, "connect", connect)
    return logs


def _contract() -> dict[str, Any]:
    package = "omnimarket.nodes.node_lab_job_check_effect"
    text = resources.files(package).joinpath("contract.yaml").read_text()
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


async def test_each_read_opens_on_the_address_of_its_declared_binding(
    opened: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", _INTERNAL)
    monkeypatch.setenv("OMNIDASH_ANALYTICS_DB_URL", _HOOKS)

    store = await PostgresLabJobCheckStore.connect_default()
    await store.open_jobs()
    await store.relay(_SINCE, _UNTIL)

    internal = " ".join(opened[_INTERNAL])
    hooks = " ".join(opened[_HOOKS])
    assert "lab_job_state" in internal
    assert "hook_events" not in internal
    assert "hook_events" in hooks
    assert "lab_job_state" not in hooks


@pytest.mark.parametrize(
    ("missing", "binding"),
    [
        ("OMNINODE_INTERNAL_DB_URL", "omninode_runtime_service"),
        ("OMNIDASH_ANALYTICS_DB_URL", "app_dashboard"),
    ],
)
async def test_an_unset_address_is_refused_by_variable_and_binding(
    opened: dict[str, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
    binding: str,
) -> None:
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", _INTERNAL)
    monkeypatch.setenv("OMNIDASH_ANALYTICS_DB_URL", _HOOKS)
    monkeypatch.delenv(missing)

    with pytest.raises(RuntimeError, match=rf"{missing}.*{binding}"):
        await PostgresLabJobCheckStore.connect_default()
    assert opened == {}


def test_the_declared_bindings_are_the_ones_the_topology_names() -> None:
    text = (
        resources.files("omnibase_infra.topology")
        .joinpath("instances/local.yaml")
        .read_text()
    )
    bindings = yaml.safe_load(text)["databases"]["application"]["bindings"]
    contract = _contract()
    for block in ("reads_source", "hook_events_source"):
        declared = contract[block]
        assert bindings[declared["binding_ref"]]["dsn_env"] == declared["dsn_env"]


def test_the_internal_relations_are_declared_as_reads() -> None:
    tables = _contract()["db_io"]["db_tables"]
    assert {(t["schema"], t["name"], t["access"]) for t in tables} == {
        ("omninode_internal", name, "read")
        for name in ("lab_job_state", "work_ledger_rows", "pr_state")
    }
