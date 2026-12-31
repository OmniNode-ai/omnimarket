# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24859: price a BYOK call from the catalogue's declared price.

The delegation projection re-prices actual cost through the serving tier's typed
cost model. A call made on a customer's own key (BYOK) serves on the
``tenant_overlay`` tier, which has no typed cost model, so the recompute books
``cost_usd=0.0`` with ``cost_measurement_source=no_cost_model`` even though the
BYOK catalogue declares a price for that backend and model. This module resolves
that declared price and converts the measured tokens to USD. Every arm that
cannot prove a priced BYOK call returns ``None``, so the caller keeps its
existing behaviour: a call on a house key is never priced here, and a model with
no declared price stays unpriced rather than booked at a tier rate.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from omnimarket.handlers.model_catalog import (
    live_model_price,
    models_dev_price_with_read_time,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_backend_by_endpoint,
    resolve_byok_backend_by_id,
)
from omnimarket.models.provider_price_lists import ModelPriceTable

logger = logging.getLogger(__name__)

_PER_1M = Decimal("1000000")


def _log_unpriced(
    backend_id: str | None, endpoint_url: str | None, model_name: str, reason: str
) -> None:
    """One INFO line for a BYOK pricing arm that returned ``None`` (OMN-26953)."""
    logger.info(
        "BYOK call not priced: backend_id=%s endpoint_url=%s model=%s reason=%s",
        backend_id,
        endpoint_url,
        model_name,
        reason,
    )


def byok_priced_actual_cost(
    *,
    backend_id: str | None,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    endpoint_url: str | None = None,
    table: ModelPriceTable | None = None,
) -> float | None:
    """Return the catalogue-priced USD cost of one BYOK call, or ``None``.

    ``None`` whenever the call is not a priced call on a customer's own key: no
    backend, a non-BYOK backend, a backend that cannot be resolved, or a model
    the catalogue prices nowhere. A real overlay terminal carries no
    ``backend_id`` (the canonical result has no such field, OMN-24874), so a
    caller that knows the call served on the tenant overlay tier passes the
    terminal's ``endpoint_url``: with no ``backend_id`` the routable catalogue
    row for that endpoint stands in for it (OMN-26953). The caller alone proves
    the call was on a customer's key; an endpoint can also be a house rung's.
    Every ``None`` logs one INFO line that names which arm it was, so a runtime
    log shows why a BYOK call stayed unpriced. Otherwise the measured tokens
    are priced at the declared ``(input, output)`` USD-per-1M rates, computed in ``Decimal`` and
    returned as a ``float``. ``table`` holds the rows of the cloud's price table, which
    come before every other price. One INFO line per priced call names the source that
    priced it (the provider's own list, catalogue, model registry or models.dev) and,
    for a list or models.dev, the time it was read, so a runtime log shows which leg
    of the lookup ran.
    """
    if backend_id:
        backend = resolve_byok_backend_by_id(backend_id)
        if backend is None:
            _log_unpriced(backend_id, endpoint_url, model_name, "backend_not_byok")
            return None
    elif endpoint_url:
        backend = resolve_byok_backend_by_endpoint(endpoint_url)
        if backend is None:
            _log_unpriced(
                backend_id, endpoint_url, model_name, "endpoint_not_byok_catalogue"
            )
            return None
    else:
        _log_unpriced(backend_id, endpoint_url, model_name, "no_backend_or_endpoint")
        return None
    priced = live_model_price(
        backend.backend_id,
        backend.endpoint_url,
        model_name,
        models_dev_price=models_dev_price_with_read_time,
        table=table,
    )
    if priced is None:
        _log_unpriced(backend_id, endpoint_url, model_name, "model_has_no_price")
        return None
    (price_in, price_out), price_source, price_read_at = priced
    logger.info(
        "BYOK call priced: backend_id=%s model=%s price_source=%s price_read_at=%s",
        backend.backend_id,
        model_name,
        price_source,
        price_read_at,
    )
    return float(
        (Decimal(prompt_tokens) * price_in + Decimal(completion_tokens) * price_out)
        / _PER_1M
    )


__all__: list[str] = ["byok_priced_actual_cost"]
