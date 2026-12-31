# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The receipts table the lane refresh tick reads has a migration, a declaration and a read that finds it (OMN-17541)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers import (
    handler_lane_refresh_schedule as mod,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    ModelLaneReceipt,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[2]
NODE = "node_lane_mirror_refresh_scheduled_effect"
NODE_DIR = ROOT / "src/omnimarket/nodes" / NODE
TABLE = "lane_mirror_receipts"
QUALIFIED = f"omninode_internal.{TABLE}"


def _runner() -> Any:
    spec = importlib.util.spec_from_file_location(
        "run_projection_migrations", ROOT / "scripts/run-projection-migrations.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql() -> str:
    found = dict(_runner().discover_migration_dirs(NODE))
    assert NODE in found, (
        "the declared migration runner finds no migration for the node"
    )
    files = sorted(found[NODE].glob("*.sql"))
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    return re.sub(r"--[^\n]*", "", text)


def test_the_migration_creates_every_column_the_reader_maps() -> None:
    body = re.search(
        rf"CREATE TABLE IF NOT EXISTS {re.escape(QUALIFIED)}\s*\((.*?)\n\);",
        _sql(),
        re.DOTALL,
    )
    assert body is not None
    columns = {
        line.split()[0]
        for line in body.group(1).splitlines()
        if line.strip() and line.split()[0].islower()
    }
    assert columns == set(ModelLaneReceipt.model_fields)
    assert re.search(
        r"PRIMARY KEY\s*\(\s*lane_id,\s*identity_hash,\s*attempt\s*\)", body.group(1)
    )


def test_the_migration_lets_the_runtime_role_read_the_table() -> None:
    assert re.search(
        rf"GRANT SELECT[^;]*ON {re.escape(QUALIFIED)}\s+TO omninode_runtime;", _sql()
    )


def test_the_contract_declares_the_table_the_schedule_names() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text("utf-8"))
    (declared,) = contract["db_io"]["db_tables"]
    assert declared["name"] == contract["schedule"]["receipts_table"] == TABLE
    assert declared["schema"] == "omninode_internal"
    assert (NODE_DIR / "migrations" / declared["migration"]).is_file()


@pytest.mark.parametrize("query", ["", "?sslmode=require"])
def test_the_reader_looks_in_the_schema_the_table_is_declared_in(
    query: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No deployed role sets a search_path, so a bare table name would resolve to public.
    url = f"postgresql://u:p@h:5432/d{query}"

    class _Binding:
        def resolve_database_url(self) -> str:
            return url

    class _Store:
        async def write_version(self, record: Any) -> bool:
            raise AssertionError("a reader never writes the store")

        async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
            return None

    monkeypatch.setattr(mod, "resolve_projection_read_binding", _Binding)
    reader: Any = mod.open_projection_reader(store=_Store())
    parts = urlsplit(reader._dsn)
    assert parts.netloc == "u:p@h:5432"
    params = parse_qs(parts.query)
    assert params["options"] == ["-csearch_path=omninode_internal"]
    assert params.get("sslmode") == (["require"] if query else None)
