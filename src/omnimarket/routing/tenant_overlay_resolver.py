# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Per-tenant delegation routing overlay resolver (OMN-15631 v1(a)).

Reads ``delegation_routing_tenant_overlay`` (migration 0001 under
``node_delegation_routing_reducer/migrations``) and resolves a tenant's
BACKEND BINDING override for one ``task_type`` -- the tenant-scoped
counterpart to :mod:`omnimarket.routing.roi_overlay`, following the identical
architecture for the identical reason:

    The routing reducer (``node_delegation_routing_reducer``) is a REDUCER --
    a pure, deterministic function with read-only *config* I/O only
    (``requires_network: false``). A live DB read inside ``delta`` would break
    fresh-process/live parity and golden-chain replay (OMN-12974). So the
    split is:

      * ``resolve_tenant_overlay_db`` / ``resolve_tenant_overlay`` (this
        module) -- the I/O boundary.
      * ``delta`` (the reducer) -- accepts the resolved overlay as a pure
        INPUT (``tenant_overlay=None`` by default, in which case behaviour is
        byte-identical to before this change -- AC4 tenant-zero equivalence).

AC6 seam (field-by-field, PR-body deliverable -- see migration 0001's header
for the full precedence writeup):

    Row (``delegation_routing_tenant_overlay``) -> :class:`ModelTenantRoutingOverlayBackend`
    is a 1:1 field mapping, no renaming, no derived fields:
        tenant_id, task_type, backend_id, endpoint_url, model_name  -- required
        secret_ref, timeout_ms, max_tokens                          -- optional

    Precedence: a matching (tenant_id, task_type) row WHOLESALE-REPLACES the
    platform-resolved backend for that pair -- it is never field-merged
    against the platform default (mixing a tenant's endpoint_url with the
    platform's model_name would silently address the wrong provider with the
    wrong model id). Routing STRUCTURE (tier order, escalation policy,
    pricing ceilings) is platform-fixed in v1(a) and is not represented here
    at all -- see ``delta``'s tenant-overlay short-circuit.

v1(a) explicit non-goals (design-feasibility comment 41f99997):
    - No DB-enforced cross-tenant denial (AC2) -- this table carries no RLS.
      Isolation here is an application-level ``tenant_id = ...`` filter only.
      AC2 is a follow-on ticket blocked on OMN-14894/OMN-15356.
    - Platform default remains the existing repo-YAML resolution
      (``_load_bifrost_endpoints``) -- NOT yet rows in ``platform_catalog``.
      A tenant with no overlay row resolves the unchanged platform-default
      path (AC3's "no overlay -> platform default" half); the "provably
      vendor-neutral platform_catalog row" half of AC3 requires that separate
      migration and is out of v1(a)'s scope.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import datetime

from omnimarket.handlers.tenant_identity_forms import sync_tenant_identity_forms
from omnimarket.models.model_house_tenant import HOUSE_TENANT_SLUG, is_house_tenant
from omnimarket.models.model_tenant_routing_overlay_backend import (
    ModelTenantRoutingOverlayBackend as ModelTenantRoutingOverlayBackend,
)
from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    TENANT_CREDENTIALS_TABLE,
    ProtocolTenantOverlayReader,
    _select_pool_key_and_models,
)
from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    _not_expired as _not_expired,
)
from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    _select_pool_secret_ref as _select_pool_secret_ref,
)
from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    _selected_key_model as _selected_key_model,
)

logger = logging.getLogger(__name__)

#: Same DSN the sibling ROI overlay reads (omnimarket.routing.roi_overlay) --
#: one canonical Postgres this package talks to for routing-time reads.
_ENV_TENANT_OVERLAY_DSN = "OMNIDASH_ANALYTICS_DB_URL"

#: Table created by migration 0001 (node_delegation_routing_reducer/migrations).
TENANT_OVERLAY_TABLE = "delegation_routing_tenant_overlay"


#: Sentinel stored in ``task_type`` for a row that binds EVERY task type of one
#: tenant to one backend (OMN-17372).
#:
#: Why the table needed this. The BYOK bridge writes an overlay row from a
#: customer's ``credential-registered`` event, and that event carries a
#: provider and a ref -- it carries no task type, because the customer
#: registered a KEY, not a per-task-class routing policy. The alternative was a
#: fan-out of one row per declared task class at registration time, which would
#: couple the credential projection to ``task_class_contracts.v1.yaml`` and
#: silently strand any class added later. One sentinel row says the true thing
#: instead: *this tenant's delegations run on this tenant's own key*, which is
#: also exactly OMN-17372 ruling 3 ("no keyless customers on the cloud; every
#: customer brings their own provider key").
#:
#: Precedence is unchanged and strictly narrower-wins: an exact
#: ``(tenant_id, task_type)`` row still WHOLESALE-replaces the platform backend
#: for that pair, and is consulted FIRST. The sentinel is only reached when no
#: exact row exists, so every pre-OMN-17372 row keeps its exact semantics and
#: the ``UNIQUE (tenant_id, task_type)`` constraint keeps holding it. ``*`` is
#: not a pattern and is never interpreted as one -- it is an equality-matched
#: literal, and no real task type can collide with it because task types are
#: identifiers in ``task_class_contracts.v1.yaml``.
BYOK_ALL_TASK_TYPES = "*"

#: Cost label carried by a decision resolved from a HOUSE overlay row
#: (OMN-19186).
#:
#: The customer arm of this table labels its decisions ``tenant_byok`` --
#: literally "the tenant brought their own key". The house did not: it owns the
#: GPU the row points at, and a house rung typically has no ``secret_ref`` at
#: all. Reusing the customer label would file our own inference under customer
#: bring-your-own-key spend, which is a reporting defect that stays invisible
#: until someone reads a bill and finds house GPU time in a customer's column.
HOUSE_OVERLAY_COST_TIER = "house_overlay"


def resolve_tenant_overlay_db() -> ProtocolTenantOverlayReader | None:
    """Resolve a read-only adapter for ``delegation_routing_tenant_overlay``.

    Gated on the same ``OMNIDASH_ANALYTICS_DB_URL`` DSN
    :func:`omnimarket.routing.roi_overlay.resolve_context_roi_db` reads.
    Returns ``None`` when the DSN is unset or construction fails, so the
    caller falls through to the unchanged platform-default resolution path
    (fail-OPEN for outage — this mirrors the ROI overlay's posture: a
    tenant-overlay read failure must never break a delegation that the
    platform default would have served).

    ``delegation_routing_tenant_overlay`` carries NO RLS in v1(a) (migration
    0001) — reusing ``PostgresReadDatabaseAdapter`` here is for its `query()`
    convenience only; the GUC it sets is inert against this specific table
    because no policy on it references ``app.tenant_id``. Do not read this as
    RLS coverage — AC2 (DB-enforced denial) is explicitly deferred.
    """
    dsn = os.environ.get(_ENV_TENANT_OVERLAY_DSN, "").strip()
    if not dsn:
        return None
    try:
        from omnimarket.projection.postgres_read_database import (
            PostgresReadDatabaseAdapter,
        )

        return PostgresReadDatabaseAdapter(dsn, tenant_id=HOUSE_TENANT_SLUG)
    except Exception:
        logger.warning(
            "resolve_tenant_overlay_db failed to construct a read adapter from "
            "%s; tenant overlay resolution disabled (platform default only)",
            _ENV_TENANT_OVERLAY_DSN,
            exc_info=True,
        )
        return None


def resolve_tenant_overlay(
    db: ProtocolTenantOverlayReader | None,
    *,
    tenant_id: str | None,
    task_type: str,
    selector_key: str | None = None,
    now: datetime | None = None,
    secret_resolvable: Callable[[str], bool] | None = None,
) -> ModelTenantRoutingOverlayBackend | None:
    """Resolve a tenant's routing overlay for one ``task_type``, or ``None``.

    Pure I/O-boundary function (mirrors ``resolve_roi_overlay``): the caller
    (the routing handler's bus/local dispatch boundary) reads this ONCE per
    request and threads the RESULT into ``delta()`` as a pure input --
    ``delta()`` itself never touches the database (REDUCER_GENERIC purity).

    Unattributed fast path: ``tenant_id`` unset returns ``None`` WITHOUT
    issuing a query. A request that names no tenant has no tenant to scope to,
    and defaulting it to the house tenant is exactly the conflation this table
    must not make.

    OMN-19186: the HOUSE tenant is no longer part of that fast path. It was,
    and the consequence was that the one binding surface reachable by a store
    write -- no pull request, no restart -- was available to every customer and
    to nobody else, which is why our own lab configuration ended up hardcoded
    in product source. A house row is now read exactly as a customer row is.

    That moves OMN-15631's AC4 ("tenant-zero unchanged") from a property of
    the fast path to a property of ``tenant_id`` SCOPING: every query this
    function issues filters on the caller's own ``tenant_id``, so a customer
    row cannot answer a house request and a house row cannot answer a
    customer's. AC4 is re-proven on that basis in
    ``tests/nodes/node_delegation_routing_reducer/test_omn19186_house_tenant_overlay.py``,
    which asserts the isolation WHILE asserting that the query was issued --
    the only observation that distinguishes a scoped miss from a
    short-circuited one. With no house row present the resolution is still
    byte-identical to tenant-zero's previous behaviour, at the cost of one
    indexed point read per request.

    What did NOT change, and must not be read as changed: this table still
    carries no RLS in v1(a) (migration 0001; AC2 deferred behind
    OMN-14894/OMN-15356). Isolation here is application-level scoping, stated
    plainly rather than implied -- any identity holding the connection this
    resolver reads through can read every tenant's rows.

    Resolution order (OMN-17372), narrower first:
        1. the exact ``(tenant_id, task_type)`` row -- unchanged v1(a) semantics;
        2. the tenant's ``(tenant_id, "*")`` row (:data:`BYOK_ALL_TASK_TYPES`),
           written by the BYOK bridge from a ``credential-registered`` event.
    A resolved sentinel row is returned with ``task_type`` set to the REQUESTED
    task type, so ``delta()`` sees the same shape either path produced.

    Fail-open on read errors, an absent DSN (``db is None``), or no matching
    row -- all return ``None`` and the caller falls through to the unchanged
    platform-default resolution (AC3's "no overlay -> platform default").
    A row that exists but fails to parse into
    :class:`ModelTenantRoutingOverlayBackend` (a required column is somehow
    NULL despite the ``NOT NULL`` constraint, or of the wrong type) is NOT
    absorbed into that fail-open posture -- it raises, because a malformed
    stored override is a data-integrity defect, not a telemetry outage, and
    routing tenant-zero's endpoint to a mis-shapen tenant row would be worse
    than failing loudly.
    """
    if not tenant_id or db is None:
        return None
    try:
        rows = db.query(
            TENANT_OVERLAY_TABLE,
            filters={"tenant_id": tenant_id, "task_type": task_type},
        )
        if not rows and not is_house_tenant(tenant_id):
            # OMN-21819: exact task_type across validated mirror forms wins
            # before the customer "*" sentinel; requested form stays first in
            # each pass.
            forms = sync_tenant_identity_forms(db, tenant_id)
            for alt_form in forms[1:]:
                rows = db.query(
                    TENANT_OVERLAY_TABLE,
                    filters={"tenant_id": alt_form, "task_type": task_type},
                )
                if rows:
                    break
            if not rows:
                # OMN-26220: the house never takes the sentinel. It is the
                # customer contract (a registered key means every delegation runs
                # on it); our own work takes its exact rows or the declared chain.
                # OMN-17372: fall back to the tenant's all-task-types row, which is
                # what the BYOK bridge writes from a credential-registered event.
                # Narrower-wins: this pass only happens when no exact
                # (tenant_form, task_type) row exists, so an exact row's
                # semantics are untouched.
                for tenant_form in forms:
                    rows = db.query(
                        TENANT_OVERLAY_TABLE,
                        filters={
                            "tenant_id": tenant_form,
                            "task_type": BYOK_ALL_TASK_TYPES,
                        },
                    )
                    if rows:
                        break
    except Exception:
        logger.warning(
            "tenant overlay read failed for tenant_id=%s task_type=%s; "
            "falling through to platform default",
            tenant_id,
            task_type,
            exc_info=True,
        )
        return None
    if not rows:
        return None
    row = rows[0]
    provider = _optional_str(row.get("provider"))
    picked = _select_pool_key_and_models(
        db,
        tenant_id=tenant_id,
        provider=provider,
        overlay_secret_ref=_optional_str(row.get("secret_ref")),
        overlay_model=str(row["model_name"]),
        selector_key=selector_key,
        now=now,
        secret_resolvable=secret_resolvable,
    )
    if picked is None:
        return None
    secret_ref, models = picked
    return ModelTenantRoutingOverlayBackend(
        # OMN-21819: stamp the REQUESTED tenant_id (after validating the
        # mirror pair) just as task_type stamps the requested task type below;
        # handler_delegation_routing.delta() refuses a tenant_overlay whose
        # tenant_id differs from request.tenant_id.
        tenant_id=tenant_id,
        # OMN-17372: the REQUESTED task type, not the stored one. A sentinel
        # row stores ``*``; ``delta()`` asserts the resolved overlay's
        # task_type equals the request's and would raise on the raw sentinel.
        # Stamping the request's own task type here is what makes the sentinel
        # a resolution-time expansion rather than a new reducer branch -- the
        # reducer keeps seeing exactly the shape it always saw. An exact-match
        # row is unaffected: its stored task_type already IS ``task_type``.
        task_type=task_type,
        backend_id=str(row["backend_id"]),
        provider=provider,
        endpoint_url=str(row["endpoint_url"]),
        model_name=models[0],
        models=models,
        secret_ref=secret_ref,
        timeout_ms=_optional_int(row.get("timeout_ms")),
        max_tokens=_optional_int(row.get("max_tokens")),
    )


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"expected an int-like value, got bool: {value!r}")
    if isinstance(value, int | str):
        return int(value)
    raise ValueError(
        f"expected an int-like value, got {type(value).__name__}: {value!r}"
    )


__all__: list[str] = [
    "BYOK_ALL_TASK_TYPES",
    "HOUSE_OVERLAY_COST_TIER",
    "TENANT_CREDENTIALS_TABLE",
    "TENANT_OVERLAY_TABLE",
    "ModelTenantRoutingOverlayBackend",
    "ProtocolTenantOverlayReader",
    "resolve_tenant_overlay",
    "resolve_tenant_overlay_db",
]
