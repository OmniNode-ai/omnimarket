# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fill the shared savings_priced_models table from the pricing manifest (OMN-26444, decision FILL-26444).

The shared savings view applies priced_spend's named-price rule in SQL, so the database holds each model the pricing manifest names and whether it is free, the same rows the local store keeps in local_priced_models. The metering writer runs this through its own adapter before the shared metering refresh reads any run, so the view and the fold read one manifest. The table holds no tenant, so the write carries none, and the statement names no tenant_id. It lives here, a shared package, so the metering node does not import the savings node.

OMN-27499: priced_spend also prices a run on a customer's own key from its provider's catalogue, the model registry or models.dev. The metering writer stores each (backend, model) pair the stored runs name that one of them prices, with priced_spend's own lookup, in savings_priced_byok_pairs, which holds no tenant either; its statements are here beside the models'.
"""

from __future__ import annotations

from typing import Any, Protocol

from omnimarket.models.model_local_install_schema import local_priced_models_rows

# One statement, so the replace is atomic: the manifest's rows are upserted and every row the manifest no longer names is removed; the upserted and deleted rows are disjoint, so no key is both inserted and deleted.
FILL_SQL = """
WITH fresh AS (
    SELECT model_key, free
    FROM unnest($1::text[], $2::boolean[]) AS manifest(model_key, free)
), upserted AS (
    INSERT INTO public.savings_priced_models (model_key, free)
    SELECT model_key, free FROM fresh
    ON CONFLICT (model_key) DO UPDATE SET free = EXCLUDED.free
    RETURNING model_key
)
DELETE FROM public.savings_priced_models
WHERE model_key <> ALL($1::text[])
"""


# The (backend, model) pairs the stored runs name, for the catalogue's backends only: delegated_to and the model as the view joins them, kept as stored.
VISIBLE_PAIRS_SQL = """
SELECT DISTINCT delegated_to AS backend_id,
       COALESCE(NULLIF(model_name, ''), delegated_to) AS model_key
FROM public.delegation_events
WHERE btrim(delegated_to) = ANY($1::text[])
"""
TENANT_PAIRS_SQL = f"{VISIBLE_PAIRS_SQL}AND tenant_id::text = $2\n"
HELD_PAIRS_SQL = (
    "SELECT backend_id, model_key, free FROM public.savings_priced_byok_pairs"
)
# One statement, so a reader never sees half a fill; no pair is in both lists.
FILL_PAIRS_SQL = """
WITH upserted AS (
    INSERT INTO public.savings_priced_byok_pairs (backend_id, model_key, free)
    SELECT backend_id, model_key, free
    FROM unnest($1::text[], $2::text[], $3::boolean[])
        AS priced(backend_id, model_key, free)
    ON CONFLICT (backend_id, model_key) DO UPDATE SET free = EXCLUDED.free
    RETURNING backend_id
)
DELETE FROM public.savings_priced_byok_pairs AS held
USING unnest($4::text[], $5::text[]) AS gone(backend_id, model_key)
WHERE held.backend_id = gone.backend_id AND held.model_key = gone.model_key
"""


class ProtocolPricedModelsWriter(Protocol):
    """The part of the writer's adapter the fill uses."""

    async def execute(
        self,
        query: str,
        *params: Any,
        tenant: str | None = None,
    ) -> list[dict[str, Any]]: ...


def priced_models_fill_args() -> tuple[list[str], list[bool]]:
    """The manifest's model keys and whether each is free, as the two arrays FILL_SQL takes."""
    rows = local_priced_models_rows()
    return [key for key, _ in rows], [bool(free) for _, free in rows]


async def refresh_shared_priced_models(db: ProtocolPricedModelsWriter) -> int:
    """Replace the table's rows with the manifest's in one statement, with no tenant; return the row count."""
    keys, frees = priced_models_fill_args()
    await db.execute(FILL_SQL, keys, frees, tenant=None)
    return len(keys)


__all__ = [
    "FILL_PAIRS_SQL",
    "FILL_SQL",
    "HELD_PAIRS_SQL",
    "TENANT_PAIRS_SQL",
    "VISIBLE_PAIRS_SQL",
    "ProtocolPricedModelsWriter",
    "priced_models_fill_args",
    "refresh_shared_priced_models",
]
