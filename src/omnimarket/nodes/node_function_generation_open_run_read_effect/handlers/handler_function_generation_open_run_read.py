# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a page of open runs or look up one earlier pass by key.

EFFECT, Definition-B. A page request returns open runs. A continuation gets one stored row. Each request has
its own handler class, so that each ``handle()`` declares one request model: that is how the runtime knows to
hand a handler on a ``db_io`` contract the typed request. Exemplar:
``node_function_generation_test_effect`` (stored setting, injected outside call).

The stored run state is the authority on what is open; the reducer's list of open runs is only a shortcut.
A page is a page of rows of any state, in key order after a stored position, so one tick reads at most the
stored page size. A row that is not open is read and left out: an ended run is never listed again.
The table is the one the reducer's ``state_io`` writes. The stored settings name where its database address is found.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Literal, NamedTuple
from uuid import UUID

import asyncpg
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.function_generation import (
    ModelGenerationEarlierRunDue,
    ModelGenerationEarlierRunFound,
    ModelGenerationOpenRunsFound,
    ModelGenerationPageDue,
    ModelGenerationRow,
    job_key_of,
)
from omnimarket.models.overlay_documents.model_function_generation_open_runs_overlay import (
    ModelFunctionGenerationOpenRunsOverlay,
)
from omnimarket.projection.runner import ModelProjectionRuntimeBinding

# --- moved from overlay.py ---

NODE_NAME = "node_function_generation_open_run_read_effect"


def load_search_settings(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelFunctionGenerationOpenRunsOverlay | None:
    try:
        return load_store_setting(
            NODE_NAME,
            ModelFunctionGenerationOpenRunsOverlay,
            environ,
            store=store,
        )
    except NodeOverlayError:
        return None


# --- the handler ---

logger = logging.getLogger(__name__)

#: The state the reducer's row holds while its run is open.
_OPEN = "OPEN"

PAGE_SQL = """
SELECT job_key, state, payload -> 'run' ->> 'run_id' AS run_id
  FROM public.function_generation_workflow_state
 WHERE job_key > $1
 ORDER BY job_key
 LIMIT $2
"""


class GenerationEarlierRunFound(ModelGenerationEarlierRunFound):
    """The reader's declared reply to a single-run lookup."""


class StoredRunKey(NamedTuple):
    """What a page says of one stored row."""

    job_key: str
    state: str
    run_id: str | None


PageReader = Callable[[str, str, int], Awaitable[Sequence[StoredRunKey]]]


RunReader = Callable[[str, str], Awaitable[ModelGenerationRow | None]]


def _database_url(secret_ref: str) -> str:
    # Only the database reference of the binding is used: this node holds no consumer.
    binding = ModelProjectionRuntimeBinding.model_construct(
        kafka_bootstrap_servers="", database_url_secret_ref=secret_ref
    )
    return binding.resolve_database_url()


async def read_run(secret_ref: str, key: str) -> ModelGenerationRow | None:
    """Read one snapshot through the same declared relation as the open-run search."""
    connection = await asyncpg.connect(_database_url(secret_ref))
    try:
        payload = await connection.fetchval(
            "SELECT payload FROM public.function_generation_workflow_state WHERE job_key = $1",
            key,
        )
    finally:
        await connection.close()
    if payload is None:
        return None
    if isinstance(payload, dict):
        return ModelGenerationRow.model_validate(payload)
    return ModelGenerationRow.model_validate_json(payload)


async def read_page(secret_ref: str, after: str, limit: int) -> Sequence[StoredRunKey]:
    """At most ``limit`` rows whose key follows ``after``, in key order."""
    connection = await asyncpg.connect(_database_url(secret_ref))
    try:
        rows = await connection.fetch(PAGE_SQL, after, limit)
    finally:
        await connection.close()
    return [StoredRunKey(r["job_key"], r["state"], r["run_id"]) for r in rows]


class HandlerFunctionGenerationOpenRunRead:
    """EFFECT: read the next page of stored runs and name those that are open."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def __init__(
        self,
        *,
        settings: Callable[
            [], ModelFunctionGenerationOpenRunsOverlay | None
        ] = load_search_settings,
        reader: PageReader = read_page,
    ) -> None:
        self._settings = settings
        self._reader = reader

    async def handle(
        self, request: ModelGenerationPageDue
    ) -> ModelGenerationOpenRunsFound:
        setting = self._settings()
        if setting is None:
            reason = "the stored settings of the open run search are unread"
            logger.warning("%s: no run is looked for", reason)
            return ModelGenerationOpenRunsFound(
                after=request.after, next_after=request.after, unread=reason
            )
        rows = await self._reader(
            setting.database_url_secret_ref, request.after, setting.page_size
        )
        return ModelGenerationOpenRunsFound(
            after=request.after,
            next_after=rows[-1].job_key if len(rows) == setting.page_size else "",
            run_ids=tuple(
                UUID(r.run_id) for r in rows if r.state == _OPEN and r.run_id
            ),
        )


class HandlerFunctionGenerationEarlierRunRead:
    """EFFECT: look up one earlier run by key and say why when it cannot be handed on."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def __init__(
        self,
        *,
        settings: Callable[
            [], ModelFunctionGenerationOpenRunsOverlay | None
        ] = load_search_settings,
        run_reader: RunReader = read_run,
    ) -> None:
        self._settings = settings
        self._run_reader = run_reader

    async def handle(
        self, request: ModelGenerationEarlierRunDue
    ) -> GenerationEarlierRunFound:
        setting = self._settings()
        key = job_key_of(request.earlier_run_id)
        unread = ""
        row = None
        if setting is None:
            unread = "the stored settings of the run reader are unread"
        else:
            try:
                row = await self._run_reader(setting.database_url_secret_ref, key)
            except (
                asyncpg.PostgresError,
                asyncpg.InterfaceError,
                OSError,
                ValueError,
                RuntimeError,
            ):
                unread = "the earlier row could not be read"
            else:
                if row is None:
                    unread = "unknown earlier run"
                elif row.job_key != key or row.run is None:
                    unread = "the earlier row holds no matching run"
                elif row.state == _OPEN:
                    unread = "the earlier run is still open"
        return GenerationEarlierRunFound(
            correlation_id=request.correlation_id,
            run_id=request.run_id,
            earlier_run_id=request.earlier_run_id,
            run=row.run if row and not unread else None,
            unread=unread,
        )


__all__ = [
    "NODE_NAME",
    "PAGE_SQL",
    "HandlerFunctionGenerationEarlierRunRead",
    "HandlerFunctionGenerationOpenRunRead",
    "StoredRunKey",
    "load_search_settings",
    "read_page",
]
