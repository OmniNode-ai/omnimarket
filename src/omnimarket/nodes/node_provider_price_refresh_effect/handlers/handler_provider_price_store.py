# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The table ``omninode_internal.provider_price_lists`` (OMN-26688 AC20)."""

from __future__ import annotations

import contextvars
import importlib
import os
import queue
import socket
import threading
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import datetime
from importlib import resources
from typing import Any

import yaml
from pydantic import SecretStr

from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.nodes.node_provider_price_refresh_effect.models import (
    ModelProviderListedPrice,
    ModelProviderPriceStoreRequest,
    ModelProviderPriceStoreResult,
)

# psycopg2 ships no type stubs; load it as Any rather than suppress the import.
psycopg2: Any = importlib.import_module("psycopg2")
_extras: Any = importlib.import_module("psycopg2.extras")

_CONTRACT = yaml.safe_load(
    resources.files("omnimarket.nodes.node_provider_price_refresh_effect")
    .joinpath("contract.yaml")
    .read_text(encoding="utf-8")
)
_DSN_ENV: str = _CONTRACT["writes_source"]["dsn_env"]
_SECONDS: int = _CONTRACT["config"]["provider_price_refresh"][
    "database_timeout_seconds"
]

_NEWEST = (
    "SELECT provider, max(read_at) FROM omninode_internal.provider_price_lists"
    " WHERE read_at <= %s GROUP BY provider"
)
_WRITE = """
    INSERT INTO omninode_internal.provider_price_lists
        (provider, model_id, input_usd_per_million, output_usd_per_million,
         context_tokens, max_output_tokens, read_at)
    VALUES %s
    ON CONFLICT (provider, model_id) DO UPDATE SET
        input_usd_per_million = EXCLUDED.input_usd_per_million,
        output_usd_per_million = EXCLUDED.output_usd_per_million,
        context_tokens = EXCLUDED.context_tokens,
        max_output_tokens = EXCLUDED.max_output_tokens,
        read_at = EXCLUDED.read_at
"""

# The last two are the computer's own: no free handle, no new thread.
_FAILURES = (psycopg2.Error, OSError, RuntimeError)


def _address() -> str:
    """The database's address from the runtime's secret store, and where that does not
    name it, as in the cloud, from the setting that the runtime was started with.

    The first question to the store can wait for its server without an end, so it is
    asked on a thread of its own, which is left behind when it takes too long.
    """
    answers: queue.Queue[SecretStr | Exception | None] = queue.Queue()

    def ask() -> None:
        try:
            answers.put(
                resolve_api_key_loop_safe(
                    _DSN_ENV, required=False, env_var_fallback=_DSN_ENV
                )
            )
        except Exception as exc:
            answers.put(exc)

    context = contextvars.copy_context()  # It may carry an injected store.
    threading.Thread(target=context.run, args=(ask,), daemon=True).start()
    try:
        found = answers.get(timeout=_SECONDS)
    except queue.Empty:
        raise TimeoutError from None
    if isinstance(found, Exception):
        raise found
    return found.get_secret_value() if found else ""


@contextmanager
def _in_time(conn: Any) -> Iterator[None]:
    """Cuts the line when the server has not answered in time, so that the wait ends.

    The server's own limit does not help when the server says nothing any more. The line
    is a second handle on the same socket: the first one's number may be reused.
    """
    with socket.socket(fileno=os.dup(conn.fileno())) as line:
        limit = threading.Timer(_SECONDS, line.shutdown, (socket.SHUT_RDWR,))
        limit.daemon = True
        limit.start()
        try:
            yield
        finally:
            limit.cancel()
            limit.join()


@contextmanager
def _connected(dsn: str) -> Iterator[Any]:
    """One connection for one call; a peer that vanished is given up, not waited for."""
    with closing(
        psycopg2.connect(
            dsn,
            connect_timeout=_SECONDS,
            keepalives_idle=_SECONDS,
            tcp_user_timeout=_SECONDS * 1000,
        )
    ) as conn:
        with _in_time(conn), conn, conn.cursor() as cur:
            cur.execute("SET statement_timeout = %s", (_SECONDS * 1000,))
        yield conn


class HandlerProviderPriceStore:
    """Writes each list whole or not at all, or says when each list was last read."""

    def handle(
        self, request: ModelProviderPriceStoreRequest
    ) -> ModelProviderPriceStoreResult:
        """A refusal is told by its kind only: its text can name the address.

        A model that its list no longer names keeps its row and the time of its last read.
        """
        refused: dict[str, str] = {}
        dsn, why = "", f"{_DSN_ENV} is not set"
        try:
            dsn = _address()
        except Exception as exc:  # Whatever the secret store raises: no read is lost.
            why = type(exc).__name__
        if dsn.strip():
            try:
                with _connected(dsn) as conn:
                    if not request.lists:
                        return self._newest_reads(conn, request.read_at)
                    for provider, models in request.lists.items():
                        try:
                            self._write(conn, provider, models, request.read_at)
                        except (*_FAILURES, ValueError) as exc:
                            refused[provider] = type(exc).__name__
                return ModelProviderPriceStoreResult(refused=refused)
            except _FAILURES as exc:
                why = type(exc).__name__
        return ModelProviderPriceStoreResult(
            refused=dict.fromkeys(request.lists or ("database",), why)
        )

    def _newest_reads(self, conn: Any, now: datetime) -> ModelProviderPriceStoreResult:
        """A time after ``now`` is left out: it was written while a clock was ahead."""
        with _in_time(conn), conn.cursor() as cur:
            cur.execute(_NEWEST, (now,))
            return ModelProviderPriceStoreResult(newest_reads=dict(cur.fetchall()))

    def _write(
        self,
        conn: Any,
        provider: str,
        models: Sequence[ModelProviderListedPrice],
        read_at: datetime,
    ) -> None:
        """One statement for the whole list, so its length does not use up the limit.
        It may name a model only once; the last one counts."""
        rows = {
            model.model_id: (
                provider,
                model.model_id,
                model.input_usd_per_million,
                model.output_usd_per_million,
                model.context_tokens,
                model.max_output_tokens,
                read_at,
            )
            for model in models
        }
        with _in_time(conn), conn, conn.cursor() as cur:
            _extras.execute_values(
                cur, _WRITE, list(rows.values()), page_size=max(1, len(rows))
            )


__all__ = ["HandlerProviderPriceStore"]
