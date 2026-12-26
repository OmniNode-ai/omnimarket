# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only: the unfinished landing rows the reread node looks at (OMN-28437).

One connection per read, closed again. The reread node's contract declares the
database by secret ref, and the projection runtime's resolver turns the ref into
the address, so no setting is read here.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources
from typing import Any

import yaml

from omnimarket.projection.runner import _resolve_database_url_secret_ref

_NODE_PACKAGE = "omnimarket.nodes.node_pr_landing_reread_effect"
_ROWS_SQL = (
    "SELECT in_flight, payload::text AS payload_json FROM pr_landing_workflow_state "
    "WHERE state NOT IN ('MERGED', 'CLOSED') ORDER BY landing_key"
)


def _database_url_secret_ref() -> str:
    text = resources.files(_NODE_PACKAGE).joinpath("contract.yaml").read_text()
    return str(yaml.safe_load(text)["row_source"]["database_url_secret_ref"])


async def read_reading_rows() -> list[Mapping[str, Any]]:
    """Every row that is not finished."""
    import asyncpg

    dsn = _resolve_database_url_secret_ref(_database_url_secret_ref())
    connection = await asyncpg.connect(  # read-only projection of the state rows
        dsn
    )
    try:
        return list(await connection.fetch(_ROWS_SQL))
    finally:
        await connection.close()


__all__: list[str] = ["read_reading_rows"]
