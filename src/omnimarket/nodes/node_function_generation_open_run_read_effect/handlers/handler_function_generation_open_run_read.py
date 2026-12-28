# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFunctionGenerationOpenRunRead: one page of the stored runs, the open ones named (OMN-28637).

EFFECT, Definition-B: ``handle(ModelGenerationPageDue) -> ModelGenerationOpenRunsFound``. Exemplar:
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
    ModelGenerationOpenRunsFound,
    ModelGenerationPageDue,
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


class StoredRunKey(NamedTuple):
    """What a page says of one stored row."""

    job_key: str
    state: str
    run_id: str | None


PageReader = Callable[[str, str, int], Awaitable[Sequence[StoredRunKey]]]


async def read_page(secret_ref: str, after: str, limit: int) -> Sequence[StoredRunKey]:
    """At most ``limit`` rows whose key follows ``after``, in key order."""
    # Only the database reference of the binding is used: this node holds no consumer.
    binding = ModelProjectionRuntimeBinding.model_construct(
        kafka_bootstrap_servers="", database_url_secret_ref=secret_ref
    )
    connection = await asyncpg.connect(binding.resolve_database_url())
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


__all__ = [
    "NODE_NAME",
    "PAGE_SQL",
    "HandlerFunctionGenerationOpenRunRead",
    "StoredRunKey",
    "load_search_settings",
    "read_page",
]
