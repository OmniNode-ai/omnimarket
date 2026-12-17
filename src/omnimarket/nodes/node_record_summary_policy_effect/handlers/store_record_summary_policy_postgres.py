# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Postgres-backed store for record summary policy rows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_ports import (
        ModelStoredPolicyRow,
    )


class _ProjectionAdapter(Protocol):
    """Minimal adapter surface required by :class:`PostgresRecordSummaryPolicyStore`."""

    def upsert_returning(
        self,
        table: str,
        conflict_key: str,
        row: dict[str, object],
        *,
        returning: tuple[str, ...] = (),
        insert_only_columns: frozenset[str] = frozenset(),
    ) -> list[dict[str, object]]: ...

    def query(
        self,
        table: str,
        filters: dict[str, object] | None = None,
        *,
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, object]]: ...


class PostgresRecordSummaryPolicyStore:
    """Reads and writes ``record_summary_policy`` rows through an injected adapter."""

    _TABLE = "record_summary_policy"
    _CONFLICT_KEY = "revision"
    _INSERT_ONLY_COLUMNS = frozenset({"behavior_hash", "document_json", "written_by"})
    _RETURNING = ("revision",)

    def __init__(self, adapter: _ProjectionAdapter) -> None:
        self._adapter = adapter

    def latest(self) -> ModelStoredPolicyRow | None:
        """Return the highest-revision stored policy row, if any."""
        from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_ports import (
            ModelStoredPolicyRow,
        )

        rows = self._adapter.query(
            self._TABLE,
            None,
            order_by="revision",
            descending=True,
            limit=1,
        )
        if not rows:
            return None
        row = rows[0]
        return ModelStoredPolicyRow(
            revision=int(str(row["revision"])),
            behavior_hash=str(row["behavior_hash"]),
            document_json=str(row["document_json"]),
            written_by=str(row["written_by"]),
        )

    def insert(self, row: ModelStoredPolicyRow) -> bool:
        """Insert ``row``; return ``True`` if written, ``False`` if the revision already existed."""
        inserted = self._adapter.upsert_returning(
            self._TABLE,
            self._CONFLICT_KEY,
            {
                "revision": row.revision,
                "behavior_hash": row.behavior_hash,
                "document_json": row.document_json,
                "written_by": row.written_by,
            },
            returning=self._RETURNING,
            insert_only_columns=self._INSERT_ONLY_COLUMNS,
        )
        return len(inserted) == 1
