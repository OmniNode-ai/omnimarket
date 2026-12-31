# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Record a provider refusal in the local store when this process reads it there."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC

from omnimarket.events.provider_quota import (
    EnumProviderQuotaOutcome,
    ModelProviderQuotaObserved,
)
from omnimarket.inference import provider_quota_state
from omnimarket.inference.provider_quota_observation import (
    ProtocolProviderQuotaObservationSink,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

logger = logging.getLogger(__name__)

# The columns SqliteProviderQuotaReader reads; the key is the one the projection upserts on.
_CREATE = """
CREATE TABLE IF NOT EXISTS provider_quota_state (
    tenant_id TEXT NOT NULL,
    credential_ref TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    model_scope TEXT NOT NULL,
    disposition TEXT,
    blocked_until TEXT,
    blocked_indefinitely INTEGER NOT NULL DEFAULT 0,
    last_provider_code TEXT,
    block_reason TEXT,
    window_seconds INTEGER,
    window_started_at TEXT,
    window_calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, credential_ref, provider_id, model_scope)
)
"""

# A later refusal never shortens a block already held. Both instants are UTC ISO text.
_UPSERT = """
INSERT INTO provider_quota_state (
    tenant_id, credential_ref, provider_id, model_scope, disposition,
    blocked_until, blocked_indefinitely, last_provider_code, block_reason
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (tenant_id, credential_ref, provider_id, model_scope) DO UPDATE SET
    disposition = excluded.disposition,
    blocked_until = excluded.blocked_until,
    blocked_indefinitely = excluded.blocked_indefinitely,
    last_provider_code = excluded.last_provider_code,
    block_reason = excluded.block_reason
WHERE provider_quota_state.blocked_indefinitely = 0
  AND (provider_quota_state.blocked_until IS NULL
       OR excluded.blocked_until IS NULL
       OR excluded.blocked_until >= provider_quota_state.blocked_until)
"""


class HandlerLocalQuotaRecord:
    """A process that runs a model itself records the refusal where its own reader looks.

    The observation is still published through ``inner``. With no lane overlay the
    reader is bound to the local SQLite store, which the projection of the published
    event does not write, so the block is recorded there as the snapshot derives it.
    """

    def __init__(
        self,
        *,
        inner: ProtocolProviderQuotaObservationSink,
        store: Callable[[], object],
    ) -> None:
        self._inner = inner
        self._store = store

    @staticmethod
    def reader_for(store: object) -> provider_quota_state.ProtocolProviderQuotaReader:
        """The reader a self-running process binds for its evidence store."""
        return provider_quota_state.resolve_provider_quota_reader_for_local_store(
            store.db_path if isinstance(store, SqliteDatabaseAdapter) else None
        )

    def emit(self, observation: ModelProviderQuotaObserved) -> None:
        self._inner.emit(observation)
        try:
            self.handle(observation)
        except Exception as exc:
            logger.warning(
                "Provider refusal not recorded locally (%s)", type(exc).__name__
            )

    def handle(self, request: ModelProviderQuotaObserved) -> ModelProviderQuotaObserved:
        if request.outcome is not EnumProviderQuotaOutcome.LIMIT_HIT:
            return request
        store = self._store()
        if not isinstance(store, SqliteDatabaseAdapter) or not isinstance(
            self.reader_for(store), provider_quota_state.SqliteProviderQuotaReader
        ):
            return request
        store.reconcile()
        snapshot = provider_quota_state.ModelProviderQuotaSnapshot.empty(
            as_of=request.observed_at
        ).with_observation(request)
        with contextlib.closing(sqlite3.connect(store.db_path)) as db, db:
            db.execute(_CREATE)
            for block in snapshot.blocks:
                until = block.blocked_until
                db.execute(
                    _UPSERT,
                    (
                        str(request.tenant_id),
                        block.credential_ref,
                        block.provider_id,
                        block.model_scope,
                        block.disposition,
                        until.astimezone(UTC).isoformat() if until else None,
                        int(block.blocked_indefinitely),
                        block.provider_code,
                        block.reason,
                    ),
                )
        return request


__all__ = ["HandlerLocalQuotaRecord"]
