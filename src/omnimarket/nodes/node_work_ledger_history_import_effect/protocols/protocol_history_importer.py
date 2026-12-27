# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The database side of the history import, as a dependency: the real one writes through the shared asyncpg adapter, the test one records."""

from __future__ import annotations

from typing import Any, Protocol


class ProtocolHistoryImporter(Protocol):
    async def apply(self, dsn: str, plan: Any, commit_every: int) -> dict[str, Any]:
        """Write the plan; return inserted_rows (int) and parity_exact (bool)."""


class AsyncpgHistoryImporter:
    async def apply(self, dsn: str, plan: Any, commit_every: int) -> dict[str, Any]:
        from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
        from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
            apply_history_import,
        )

        adapter = AsyncpgAdapter(dsn, min_size=1, max_size=1, command_timeout=600)
        await adapter.connect()
        try:
            async with adapter.pool.acquire() as conn:
                report = await apply_history_import(
                    conn, plan, commit_every=commit_every, check_parity=True
                )
        finally:
            await adapter.close()
        return {
            "inserted_rows": report.inserted_rows,
            "parity_exact": report.parity is not None and report.parity.exact,
            "database_rows": report.parity.database.count if report.parity else None,
            "database_sha256": report.parity.database.sha256 if report.parity else "",
        }


class InMemoryHistoryImporter:
    """Records each call; answers a fixed report, or raises."""

    def __init__(
        self,
        inserted_rows: int = 0,
        parity_exact: bool = True,
        raises: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[str, Any, int]] = []
        self._inserted = inserted_rows
        self._exact = parity_exact
        self._raises = raises

    async def apply(self, dsn: str, plan: Any, commit_every: int) -> dict[str, Any]:
        self.calls.append((dsn, plan, commit_every))
        if self._raises is not None:
            raise self._raises
        return {
            "inserted_rows": self._inserted,
            "parity_exact": self._exact,
            "database_rows": self._inserted,
            "database_sha256": f"in-memory-{self._inserted}",
        }
