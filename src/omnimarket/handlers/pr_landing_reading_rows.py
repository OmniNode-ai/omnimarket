# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only: the unfinished landing rows the reread node looks at (OMN-28437).

One connection per read, closed again. The variable that names the database is
declared in the reread node's contract, as the landing orchestrator declares the
one its gate facts are read from.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from importlib import resources
from typing import Any

import yaml

_NODE_PACKAGE = "omnimarket.nodes.node_pr_landing_reread_effect"
_ROWS_SQL = (
    "SELECT in_flight, payload::text AS payload_json FROM pr_landing_workflow_state "
    "WHERE state NOT IN ('MERGED', 'CLOSED') ORDER BY landing_key"
)


class PrLandingReadingRowsError(RuntimeError):
    """The landing rows cannot be read: the database is not named."""


def _dsn_env() -> str:
    text = resources.files(_NODE_PACKAGE).joinpath("contract.yaml").read_text()
    return str(yaml.safe_load(text)["row_source"]["dsn_env"])


async def read_reading_rows() -> list[Mapping[str, Any]]:
    """Every row that is not finished."""
    import asyncpg

    name = _dsn_env()
    dsn = os.environ.get(name, "")
    if not dsn.strip():
        raise PrLandingReadingRowsError(f"{name} is unset or empty")
    connection = await asyncpg.connect(  # read-only projection of the state rows
        dsn
    )
    try:
        return list(await connection.fetch(_ROWS_SQL))
    finally:
        await connection.close()


__all__: list[str] = ["PrLandingReadingRowsError", "read_reading_rows"]
