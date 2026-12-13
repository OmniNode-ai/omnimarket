# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection table as the read node's row source (OMN-26316)."""

from __future__ import annotations

import asyncio
import json

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.models.model_required_contexts_row import ModelRequiredContextsRow

_SELECT = (
    "SELECT repo, branch, contexts, audited_at FROM omninode_internal.required_contexts"
)


class SourceRequiredContextsProjection:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def read_rows(self) -> tuple[ModelRequiredContextsRow, ...]:
        return asyncio.run(self._read())

    async def _read(self) -> tuple[ModelRequiredContextsRow, ...]:
        db = AsyncpgAdapter(dsn=self._dsn, min_size=1, max_size=1)
        await db.connect()
        try:
            records = await db.execute(_SELECT)
        finally:
            await db.close()
        rows = []
        for record in records:
            contexts = record["contexts"]
            if isinstance(contexts, str):
                contexts = json.loads(contexts)
            rows.append(
                ModelRequiredContextsRow(
                    repo=record["repo"],
                    branch=record["branch"],
                    contexts=tuple(contexts),
                    audited_at=record["audited_at"],
                )
            )
        return tuple(rows)


__all__ = ["SourceRequiredContextsProjection"]
