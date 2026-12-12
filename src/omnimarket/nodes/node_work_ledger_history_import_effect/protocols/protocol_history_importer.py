# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The database side of the history import, as a dependency: the real one writes through asyncpg, the test one records."""

from __future__ import annotations

from typing import Any, Protocol

from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_history import (
    ModelHistoryImportPlan,
)


class ProtocolHistoryImporter(Protocol):
    async def apply(
        self, dsn: str, plan: ModelHistoryImportPlan, commit_every: int
    ) -> dict[str, Any]:
        """Write the plan; return inserted_rows (int) and parity_exact (bool)."""


class AsyncpgHistoryImporter:
    async def apply(
        self, dsn: str, plan: ModelHistoryImportPlan, commit_every: int
    ) -> dict[str, Any]:
        import asyncpg  # lazy: only an applying run needs the driver

        from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
            apply_history_import,
        )

        conn = await asyncpg.connect(dsn)
        try:
            report = await apply_history_import(
                conn, plan, commit_every=commit_every, check_parity=True
            )
        finally:
            await conn.close()
        return {
            "inserted_rows": report.inserted_rows,
            "parity_exact": report.parity is not None and report.parity.exact,
        }


class InMemoryHistoryImporter:
    """Records each call; answers a fixed report, or raises."""

    def __init__(
        self,
        inserted_rows: int = 0,
        parity_exact: bool = True,
        raises: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[str, ModelHistoryImportPlan, int]] = []
        self._inserted = inserted_rows
        self._exact = parity_exact
        self._raises = raises

    async def apply(
        self, dsn: str, plan: ModelHistoryImportPlan, commit_every: int
    ) -> dict[str, Any]:
        self.calls.append((dsn, plan, commit_every))
        if self._raises is not None:
            raise self._raises
        return {"inserted_rows": self._inserted, "parity_exact": self._exact}
