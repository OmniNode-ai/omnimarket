# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run's recorded cost as spend, only from a named price source.

OMN-24615 AC3, decisions D1 and D3. A stored cost is spend only when the
pricing manifest prices the model that ran, and a positive cost on a model the
manifest lists as free is a routing tier's flat rate, not a price. Any other
run is unpriced (None): the metering fold counts it in runs_unknown_spend and
gives it no saving. Stored rows are classified here, at read time, and never
rewritten (D1).

OMN-27474 AC2 (operator rulings 2026-12-17, limited by Jonah on 2026-12-18): a
zero or missing cost is measured spend $0 only on a route the routing settings
declare free or local, so the run folds as measured with its saving. A ":free"
model id, or a $0 price in the provider catalogue or models.dev, does not make a
run on any other route measured (spec r5 AC15); a model the pricing manifest
lists at $0 is priced from the manifest, as projection_delegation_savings prices
it.

OMN-27474 AC38 (operator ruling 2026-12-24): a stored cost of exactly 0 on a
model id ending ":free", with tokens recorded, is measured spend $0 on any route,
the customer's own key (tenant_overlay) included. A missing cost on a ":free" id,
a positive cost or a zero with no tokens on one, a $0 catalogue price on any
other id, and a stored zero on a model the pricing manifest prices above zero
(off a free route) still price nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from functools import cache
from typing import TYPE_CHECKING, Final

from omnibase_core.enums.enum_tier_cost_type import EnumTierCostType

from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.pricing import _load_table, resolve_tier_cost

if TYPE_CHECKING:
    from omnimarket.handlers.model_catalog import ModelsDevIndex

__all__ = [
    "OTHER_MODEL_ANSWERED",
    "historical_unpriced_zero",
    "historical_unpriced_zero_reader",
    "priced_spend",
]

#: Returns the models.dev index a stored run may be priced from (AC35).
ModelsDevReader = Callable[[], "ModelsDevIndex"]


#: In the local store's ``price_source``: a call of the run was priced as the model that was
#: asked, and the provider answered with another one and stated no charge (OMN-26688 AC3).
OTHER_MODEL_ANSWERED: Final = "other_model_answered"


def historical_unpriced_zero(
    amount: object,
    source: object,
    tier: object,
    tier_type: object,
    attempts: object,
    *models: object,
    models_dev: ModelsDevReader | None = None,
) -> bool:
    """True for a stored zero that no price stood behind. Never reprices a run.

    A charged amount is served as stored. A rejected attempt the provider
    answered (so billed) that is itself an unpriced zero makes the whole run's
    cost unknown, whatever the answering attempt cost (operator ruling
    23413-G6). Otherwise a cost source other than no_cost_model is served as
    stored. The row's own record comes first: a recorded free_local tier type
    is free, and a recorded no_cost_model source or non-free tier type is not
    made free by today's routing registry. Only a row that records neither is
    read against the registry, and only a tier it declares free_local is free;
    a tier with no cost model is not a free tier. A row that records no tier,
    tier type or source, or names no model, is served as stored, since nothing
    in it shows a priced cloud call. Otherwise the run is free only when its
    model id ends in ":free", or the pricing manifest, the provider catalogue
    for the backend the row names, or models.dev read live for that backend's
    provider (``models_dev``, AC35; never the shipped price list) declares its
    price zero.
    """
    if not _is_zero(amount):
        return False
    if _billed_unpriced_attempt(attempts, models_dev):
        return True
    recorded_source = str(source or "").strip()
    tier_cost_type = str(tier_type or "").strip().casefold()
    if recorded_source not in ("", "no_cost_model"):
        return False
    if tier_cost_type == EnumTierCostType.FREE_LOCAL.value:
        return False
    if not recorded_source and not tier_cost_type:
        tier_name = str(tier or "").strip().casefold()
        if not tier_name:
            return False
        cost = resolve_tier_cost(tier_name)
        if cost is not None and cost.cost_type is EnumTierCostType.FREE_LOCAL:
            return False
    # Every name the row records is read: delegated_to can be a backend alias
    # while routed_model names the model that answered.
    names = [str(m).strip() for m in models if m is not None and str(m).strip()]
    if not names:
        return False
    if any(_declared_free(name) for name in names):
        return False
    return not any(
        _catalogue_declares_free(backend, model)
        or _models_dev_declares_free(backend, model, models_dev)
        for backend in names
        for model in names
        if backend != model
    )


def historical_unpriced_zero_reader() -> Callable[..., bool]:
    """``historical_unpriced_zero`` for one read, with models.dev read at most once.

    The live models.dev read (``models_dev_historical_read``) happens only
    when a row names a backend whose provider models.dev lists.
    """
    from omnimarket.handlers import models_dev_historical_read

    @cache
    def models_dev() -> ModelsDevIndex:
        return models_dev_historical_read.historical_models_dev_index()

    def read(amount: object, *columns: object) -> bool:
        return historical_unpriced_zero(amount, *columns, models_dev=models_dev)

    return read


def _is_zero(amount: object) -> bool:
    if amount is None or isinstance(amount, bool):
        return False
    try:
        return Decimal(str(amount)) == 0
    except (InvalidOperation, ValueError):
        return False


def _billed_unpriced_attempt(
    attempts: object, models_dev: ModelsDevReader | None
) -> bool:
    """True when a rejected attempt the provider answered is an unpriced zero.

    The answering attempt is the row's own record and is judged from it. An
    attempt with no answer (a refusal, a timeout, a skipped rung) was not
    billed. A stored history that is not a list of attempts is ignored.
    """
    if not isinstance(attempts, str) or not attempts.strip():
        return False
    try:
        ladder = json.loads(attempts)
    except ValueError:
        return False
    if not isinstance(ladder, list):
        return False
    for attempt in ladder:
        if not isinstance(attempt, Mapping):
            continue
        if attempt.get("quality_gate_passed") is True or (
            attempt.get("acceptance_decision") == "accept"
        ):
            continue
        status = attempt.get("http_status")
        answered = (
            isinstance(status, int)
            and not isinstance(status, bool)
            and 200 <= status < 300
        ) or bool(attempt.get("finish_reason"))
        if answered and historical_unpriced_zero(
            attempt.get("cost_usd", 0.0),
            None,
            attempt.get("tier"),
            None,
            None,
            attempt.get("model_id"),
            attempt.get("backend_id"),
            models_dev=models_dev,
        ):
            return True
    return False


@cache
def _catalogue_declares_free(backend_id: str, model: str) -> bool:
    """True when the provider catalogue declares ``model`` free on ``backend_id``.

    The catalogue's declared price, then the model registry's, as a call on that
    backend books it, but never the shipped models.dev price list.
    """
    from omnimarket.handlers.routing.byok_provider_backends import (
        byok_model_price_per_1m,
        load_byok_plan_catalog,
    )

    for row in load_byok_plan_catalog().values():
        if row.backend_id == backend_id:
            price = byok_model_price_per_1m(backend_id, row.endpoint_url, model)
            return price is not None and price[0] == 0 and price[1] == 0
    return False


def _models_dev_declares_free(
    backend_id: str, model: str, models_dev: ModelsDevReader | None
) -> bool:
    """True when models.dev, read live, lists ``model`` free for the backend's provider.

    OMN-23413 AC35: with no price from the provider, models.dev's price for that
    provider and model. The index is read only for a backend whose provider
    models.dev lists.
    """
    if models_dev is None:
        return False
    from omnimarket.handlers import model_catalog, models_dev_historical_read
    from omnimarket.handlers.routing.byok_provider_backends import (
        byok_backend_provider,
    )

    provider = byok_backend_provider(backend_id)
    if provider is None or model_catalog.models_dev_provider_id(provider) is None:
        return False
    return models_dev_historical_read.models_dev_declares_free(
        models_dev(), provider, model
    )


def _declared_free(name: str) -> bool:
    """A ":free" model id, or one the pricing manifest declares at a zero price.

    A positive price does not make a stored zero free, and the run is not
    repriced here.
    """
    if name.casefold().endswith(":free"):
        return True
    table = _load_table()
    entry = table.get_entry(name) or table.get_entry(name.lower())
    return (
        entry is not None
        and entry.input_cost_per_1k == 0
        and entry.output_cost_per_1k == 0
    )


def _projection_priced_overlay_spend(
    row: Mapping[str, object], spend: Decimal
) -> Decimal | None:
    """A positive cost the delegation projection priced from the BYOK catalogue (OMN-27585).

    A call on a customer's own key serves on the tenant overlay tier and the
    canonical terminal names no backend, so the row's ``backend_id`` and
    ``delegated_to`` (the model) name no BYOK backend above. The projection prices
    that call from the endpoint it ran on (OMN-26953) and stores ``metered`` as the
    source of the cost. That pair is a named price source: a positive cost on the
    overlay tier with source ``metered``. Any other row, and a row read without
    those two columns, stays unpriced.
    """
    tier = str(row.get("cost_tier_name") or "").strip().casefold()
    source = str(row.get("cost_measurement_source") or "").strip().casefold()
    if tier == TENANT_OVERLAY_TIER_NAME and source == "metered" and spend > 0:
        return spend
    return None


def _tokens_recorded(row: Mapping[str, object]) -> bool:
    """True when the run recorded tokens in either direction; zero is the table's default, not a measurement."""
    for column in ("tokens_input", "tokens_output"):
        value = row.get(column)
        if isinstance(value, int | float | Decimal) and value != 0:
            return True
        if isinstance(value, str) and value.strip():
            try:
                if Decimal(value.strip()) != 0:
                    return True
            except InvalidOperation:
                continue
    return False


def _free_run(row: Mapping[str, object]) -> bool:
    """True for a run on a route the routing settings declare free or local (OMN-27474 AC2).

    Operator rulings 2026-12-17, "yes free = $0" and "yes local models also $0",
    limited by Jonah on 2026-12-18: only a route the routing settings declare free
    or local makes a zero or missing cost a measured $0. A route is free when the
    row records the ``free_local`` tier type, or, recording no tier type, names a
    tier the routing registry declares ``free_local``. A ":free" model id or a
    pricing-manifest entry alone does not, so a missing cost never reads as free.
    As in ``historical_unpriced_zero``, a recorded tier type that is not
    ``free_local`` is not made free by today's registry.
    """
    tier_type = str(row.get("cost_tier_type") or "").strip().casefold()
    if tier_type:
        return tier_type == EnumTierCostType.FREE_LOCAL.value
    tier = str(row.get("cost_tier_name") or "").strip().casefold()
    if not tier:
        return False
    cost = resolve_tier_cost(tier)
    return cost is not None and cost.cost_type is EnumTierCostType.FREE_LOCAL


def _served_free_model(model: str) -> bool:
    """True when the model that ran has an id ending ":free" (OMN-27474 AC38)."""
    return model.strip().casefold().endswith(":free")


def priced_spend(row: Mapping[str, object]) -> Decimal | None:
    """The row's ``cost_usd`` as spend, or None when no named price stands behind it.

    BYOK rows may also be named by their provider catalogue or models.dev entry,
    using the row's ``delegated_to`` backend id. A run on a ``free_local`` route
    with a zero or missing cost is measured spend $0 (OMN-27474 AC2); a positive
    cost on one is still no price. A stored zero on a ``:free`` model id, with
    tokens recorded, is measured spend $0 on any route (AC38), and any other
    cost on one is no price. Off a free route, a stored zero on a model the
    pricing manifest prices above zero is no price either. A positive cost on a model
    the manifest does not list is spend when the run recorded its ``price_source``
    (OMN-26688 AC3); no price list is asked then. A cost worked out at the price of
    another model than the one that answered is no price, on any model or route.
    """
    if row.get("price_source") == OTHER_MODEL_ANSWERED:
        return None  # before every rule for free: a zero is another model's price too
    raw = row.get("cost_usd")
    free = _free_run(row) and _tokens_recorded(row)
    if raw is None:
        return Decimal("0") if free else None
    try:
        spend = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    if spend == 0 and free:
        return Decimal("0")
    # OMN-27474 AC38: on a ":free" model id only a stored zero with tokens is a
    # price, a measured $0 on any route. A positive cost on one, and a zero with
    # no tokens, price nothing, ahead of the manifest, catalogue and overlay
    # branches below, whatever they would say (review 2026-12-25, F29 and F31).
    # A missing cost returned above.
    # The model is ``model_name``, else ``delegated_to``: the order the savings and
    # model-routing views use, so every reading of a run names the same model.
    model = str(row.get("model_name") or row.get("delegated_to") or "")
    if _served_free_model(model):
        return Decimal("0") if spend == 0 and _tokens_recorded(row) else None
    # The manifest keys some models in lower case (qwen3.6-35b-a3b) while runs
    # record the served name (Qwen3.6-35B-A3B).
    table = _load_table()
    entry = table.get_entry(model) or table.get_entry(model.lower())
    if entry is None:
        # OMN-26688 AC3: the run recorded where its price came from (local store only).
        if row.get("price_source") and spend > 0:
            return spend
        from omnimarket.handlers import model_catalog
        from omnimarket.handlers.routing.byok_provider_backends import (
            byok_model_price_with_source,
            resolve_byok_backend_by_id,
        )

        backend_ids = (
            str(row.get("backend_id") or ""),
            str(row.get("delegated_to") or ""),
        )
        for backend_id in backend_ids:
            backend = resolve_byok_backend_by_id(backend_id)
            if backend is None:
                continue
            priced = byok_model_price_with_source(
                backend_id,
                backend.endpoint_url,
                model,
                models_dev_price=model_catalog.models_dev_price_with_read_time,
            )
            if priced is not None:
                # OMN-27474 spec r5 AC15: a catalogue "free" price prices nothing. A
                # positive cost on it is a tier's flat rate, and a zero cost reaches
                # here only off a free route and on an id not ending ":free" (both
                # returned above), where the 2026-12-18 limit leaves it unmeasured --
                # as the savings view, which prices only from the manifest, leaves it.
                # OMN-27474 F30 (review 2026-12-25): a stored zero on a model the
                # catalogue prices above zero is no price either, as for a model
                # the manifest prices above zero below.
                return spend if any(priced[0]) and spend != 0 else None
        return _projection_priced_overlay_spend(row, spend)
    free = entry.input_cost_per_1k == 0 and entry.output_cost_per_1k == 0
    if free:
        return None if spend > 0 else spend
    # OMN-27474 F30 (review 2026-12-25): a stored zero on a model the manifest
    # prices above zero is no price either. Only a route the routing settings
    # declare free or local makes a zero a measured $0 (the 2026-12-18 limit),
    # and that returned above.
    return None if spend == 0 else spend
