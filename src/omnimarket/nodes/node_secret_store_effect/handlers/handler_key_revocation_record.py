# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Carry a key revoke to the other machines through the central store (OMN-28814).

The central store is create-only, so a revoke that cannot delete a key's value
from where it runs records itself there, create-only, beside the key's
reference. A review gateway chooses a key from its host key list only after it
has read that no such record exists.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from omnimarket.handlers import cli_failure
from omnimarket.handlers.routing.central_tenant_key_store import (
    CentralStoreRefusedError,
    CentralTenantKeyStore,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
)
from omnimarket.projection.credential_publisher import (
    CredentialStoreDeleteRejectedError,
    CredentialStoreError,
    ModelCredentialRevokedEvent,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

logger = logging.getLogger(__name__)
REVOKE_RECORD_SUFFIX = "_revoked"


class HandlerKeyRevocationRecord:
    """Write the revoke record after a revoke, and read it before a key is chosen."""

    async def handle(
        self,
        request: ModelCredentialRevokedEvent,
        store: CentralTenantKeyStore,
        *,
        holds_value: bool,
    ) -> None:
        """Record the revoke beside the key; a record already there is accepted.

        ``holds_value`` is true when ``store`` is the central store the key was
        registered in. When it is false, a machine that declares no central
        store has nowhere to record, and nothing is raised for that.
        With ``holds_value``, the revoke is recorded only where the key is held, and the command fails otherwise.
        """
        try:
            if holds_value and await store.get_secret(request.api_key_ref) is None:
                cli_failure.fail(
                    "secret_revoke_not_in_effect",
                    command="onex secret revoke-tenant-key",
                    detail="the central store environment holds no key under this reference",
                    ref=request.api_key_ref,
                )
            await store.set_secret(
                f"{request.api_key_ref}{REVOKE_RECORD_SUFFIX}", "revoked"
            )
        except CentralStoreRefusedError as error:
            if error.outcome is EnumSecretStoreOutcome.EXISTS or (
                not holds_value
                and error.outcome is EnumSecretStoreOutcome.NOT_CONFIGURED
            ):
                return
            raise CredentialStoreError(
                "the revoke was published, but the central store did not record "
                f"it: {error}"
            ) from error

    async def revoke(
        self,
        publish_and_delete: Callable[..., Awaitable[str]],
        api_key_ref: str,
        *,
        tenant_id: str,
        store_choice: str,
        secret_store: Any,
        register_on_bus: Callable[..., Awaitable[Any]],
        lane: str | None,
        host_keys: Callable[[], Any],
        local_store: Callable[[], Any],
        shared_handler: Callable[[], Any],
    ) -> str:
        """Run the revoke, marking this host and recording what it could not delete."""
        central = store_choice == "central"
        marking = host_keys().marking(
            register_on_bus,
            api_key_ref,
            tenant_id,
            local_store().db_path,
            SqliteDatabaseAdapter,
        )

        async def mark_then_record(
            register: Callable[..., Awaitable[Any]], *, lane: str | None
        ) -> Any:
            try:
                return await marking(register, lane=lane)
            except CredentialStoreDeleteRejectedError:
                # Raised only after the broker acknowledged the revoke.
                revoked = ModelCredentialRevokedEvent(
                    tenant_id=tenant_id, api_key_ref=api_key_ref
                )
                store = (
                    secret_store if central else CentralTenantKeyStore(shared_handler())
                )
                await self.handle(revoked, store, holds_value=central)
                raise

        shown: str = await publish_and_delete(
            api_key_ref,
            tenant_id=tenant_id,
            central=central,
            secret_store=secret_store,
            register_on_bus=mark_then_record,
            lane=lane,
        )
        return shown

    def catalog(
        self,
        db_path: Path,
        host_keys: Callable[[], Any],
        shared_handler: Callable[[], Any],
    ) -> SimpleNamespace:
        """The gateway's catalog: a listed key stays while no revoke is recorded."""

        def opened(path: Path) -> Any:
            rows = SqliteDatabaseAdapter(path)
            return rows if path == db_path else self._unrevoked(rows, shared_handler)

        listed: SimpleNamespace = host_keys().catalog(db_path, opened)
        return listed

    def _unrevoked(
        self, listed: SqliteDatabaseAdapter, shared_handler: Callable[[], Any]
    ) -> SimpleNamespace:
        def query(
            table: str, filters: dict[str, object] | None = None
        ) -> list[dict[str, object]]:
            return [
                row
                for row in listed.query(table, filters)
                if row.get("revoked_at") is not None
                or not self._may_be_revoked(str(row["api_key_ref"]), shared_handler)
            ]

        return SimpleNamespace(query=query)

    def _may_be_revoked(
        self, api_key_ref: str, shared_handler: Callable[[], Any]
    ) -> bool:
        """True when a revoke is recorded, or the central store cannot be asked."""
        store = CentralTenantKeyStore(shared_handler())
        record = f"{api_key_ref}{REVOKE_RECORD_SUFFIX}"
        # The catalog read is synchronous and is made inside a running loop.
        with ThreadPoolExecutor() as pool:
            try:
                found = pool.submit(asyncio.run, store.get_secret(record)).result()
            except CentralStoreRefusedError:
                logger.warning(
                    "the central store could not be asked about a revoke; "
                    "the key is not chosen"
                )
                return True
        return found is not None


__all__ = ["REVOKE_RECORD_SUFFIX", "HandlerKeyRevocationRecord"]
