# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Concurrency-check settings and helpers for the node_dod_verify node."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting


class ModelCheckConcurrency(BaseModel):
    """Concurrency settings for the node_dod_verify node."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_concurrent_items: int = Field(ge=1)


def load_check_concurrency(
    contract: Mapping[str, Any],
    environ: Mapping[str, str] | None = None,
    store: Any | None = None,
) -> ModelCheckConcurrency:
    """Read the ``check_concurrency`` block from the contract and overlay via the settings store."""
    block: Mapping[str, Any] = contract["check_concurrency"]
    overlay_id: str = block["overlay_id"]
    default = ModelCheckConcurrency(max_concurrent_items=block["max_concurrent_items"])
    return load_store_setting(
        overlay_id,
        ModelCheckConcurrency,
        environ,
        store=store,
        default=default,
    )


def run_in_order[T](
    calls: Sequence[Callable[[], T]],
    max_workers: int,
) -> list[T]:
    """Run callables on a ThreadPoolExecutor, each in its own context, returning results in input order."""
    contexts = [copy_context() for _ in calls]
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            executor.submit(ctx.run, call)
            for ctx, call in zip(contexts, calls, strict=True)
        ]
        return [f.result() for f in futures]


class KeyedLocks:
    """A thread-safe registry that returns the same ``threading.Lock`` for each unique key."""

    def __init__(self) -> None:
        self._locks: dict[Any, threading.Lock] = {}
        self._guard = threading.Lock()

    def get(self, key: Any) -> threading.Lock:
        """Return the lock associated with *key*, creating it on first access."""
        with self._guard:
            if key not in self._locks:
                self._locks[key] = threading.Lock()
            return self._locks[key]
