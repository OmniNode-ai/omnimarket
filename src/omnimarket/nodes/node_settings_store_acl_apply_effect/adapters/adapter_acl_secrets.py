# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The secret adapter of the ACL apply node: HandlerSecretStore behind the handler's sync secrets protocol, create-only.

The contract names this class and the folder; the command entry builds it and hands it to the handler, which never
constructs a store. A create generates a fresh value in process, puts it create-only, and returns it once; a secret that
already exists is refused (never overwritten). No error text carries a value.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from pydantic import SecretStr

from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
    ModelSecretStoreResult,
)

_VALUE_BYTES = 32


class AclSecretError(RuntimeError):
    """A secret read or create did not succeed; the message names the secret and the outcome, never a value."""


class ProtocolSecretStoreHandler(Protocol):
    async def handle(
        self, request: ModelSecretStoreRequest
    ) -> ModelSecretStoreResult: ...


def _run(coro: Awaitable[ModelSecretStoreResult]) -> ModelSecretStoreResult:
    """Run a coroutine on a private loop in a worker thread, so a caller already inside a loop can use the sync seam."""

    async def _await() -> ModelSecretStoreResult:
        return await coro

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _await()).result()


class AclSecrets:
    def __init__(
        self,
        *,
        store_handler: ProtocolSecretStoreHandler,
        folder: str,
        read_paths: Mapping[str, str] | None = None,
    ) -> None:
        self._store = store_handler
        self._folder = folder
        self._read_paths = dict(read_paths or {})

    def _location(self, name: str) -> tuple[str, str]:
        """The folder and key a read of ``name`` takes: its declared path, or the node's folder."""
        path = self._read_paths.get(name)
        if path is None:
            return self._folder, name
        folder, _, key = path.rpartition("/")
        return folder or "/", key

    def read(self, names: tuple[str, ...]) -> Mapping[str, str]:
        values: dict[str, str] = {}
        for name in names:
            folder, key = self._location(name)
            result = _run(
                self._store.handle(
                    ModelSecretStoreRequest(
                        operation=EnumSecretStoreOperation.RESOLVE,
                        folder=folder,
                        key=key,
                    )
                )
            )
            if (
                result.outcome is not EnumSecretStoreOutcome.RESOLVED
                or result.value is None
            ):
                raise AclSecretError(
                    f"the secret {name} was not read: {result.outcome.value}"
                )
            values[name] = result.value.get_secret_value()
        return values

    def create(self, name: str) -> str:
        value = secrets.token_urlsafe(_VALUE_BYTES)
        result = _run(
            self._store.handle(
                ModelSecretStoreRequest(
                    operation=EnumSecretStoreOperation.CREATE,
                    folder=self._folder,
                    key=name,
                    value=SecretStr(value),
                )
            )
        )
        if result.outcome is not EnumSecretStoreOutcome.CREATED:
            raise AclSecretError(
                f"the secret {name} was not created: {result.outcome.value}"
            )
        return value


def connect_valkey_admin(**kwargs: Any) -> Any:
    """The handler's client factory: an asynchronous Valkey client from the bootstrap connection values."""
    from redis.asyncio import Redis

    return Redis(
        host=kwargs["host"],
        port=kwargs["port"],
        db=kwargs["database"],
        username=kwargs["username"],
        password=kwargs["password"],
    )


__all__ = ["AclSecretError", "AclSecrets", "connect_valkey_admin"]
