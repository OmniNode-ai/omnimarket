# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the node needs from the API that runs it (OMN-28737)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol


class ProtocolControlDatabase(Protocol):
    """One use of the control-plane database: a transaction, or single statements without one.

    onex-api hands in its own repository class, so the node has no pool and no
    password of its own, and a decision and its row lock share one transaction.
    """

    def begin(self) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int: ...

    def execute_void(self, sql: str, params: tuple[Any, ...] = ()) -> None: ...

    def execute_returning(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> tuple[Any, ...] | None: ...

    def fetch_one(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> tuple[Any, ...] | None: ...

    def fetch_all(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[tuple[Any, ...]]: ...

    def fetch_schema_columns(self, table_name: str) -> list[str]: ...

    def table_exists(self, table_name: str) -> bool: ...


class ProtocolKeyToComputerHost(Protocol):
    """The parts of the API that the handlers use."""

    @property
    def database(self) -> Callable[[], ProtocolControlDatabase]:
        """A new use of the control-plane database."""

    @property
    def lock_number(self) -> Callable[[str, str], int]:
        """The number of an advisory lock, by the API's own rule: namespace, then name."""

    @property
    def stored_key(self) -> Callable[[str], Awaitable[str]]:
        """The saved key for a reference, read from the key store."""

    @property
    def listed_key(self) -> Callable[[str, str], Mapping[str, Any] | None]:
        """The key list's row for a reference and an account, or ``None``."""

    @property
    def web_client(self) -> Callable[[], str]:
        """The sign-in client of the web page."""
