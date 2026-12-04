# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve requested prices from the canonical manifest."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

from omnibase_infra.models.pricing.model_pricing_table import ModelPricingTable

from omnimarket.nodes.node_metering_summary_compute import ModelCounterfactualBaseline

#: The prices already read inside a ``pinned_baselines`` block.
_PINNED: ContextVar[dict[str, ModelCounterfactualBaseline | None] | None] = ContextVar(
    "pinned_baselines", default=None
)


@contextmanager
def pinned_baselines() -> Iterator[None]:
    """Read each model's price once inside the block (OMN-26620 AC35).

    For one pass over many stored runs, which must all be priced alike:
    every ``resolve_baseline`` otherwise reads the manifest again.
    """
    token = _PINNED.set({})
    try:
        yield
    finally:
        _PINNED.reset(token)


def resolve_baseline(model_id: str) -> ModelCounterfactualBaseline | None:
    """Pin the counterfactual price from the canonical pricing manifest.

    Returns ``None`` when the model is absent from the manifest. The caller
    must not substitute another model's price: a savings figure computed
    against a baseline nobody asked for is worse than no figure, because it
    looks like the one that was asked for.
    """
    held = _PINNED.get()
    if held is None:
        return _read_baseline(model_id)
    if model_id not in held:
        held[model_id] = _read_baseline(model_id)
    return held[model_id]


def _read_baseline(model_id: str) -> ModelCounterfactualBaseline | None:
    table = ModelPricingTable.from_yaml()
    entry = table.get_entry(model_id)
    if entry is None:
        return None
    return ModelCounterfactualBaseline(
        model=model_id,
        price_in_per_1k=Decimal(str(entry.input_cost_per_1k)),
        price_out_per_1k=Decimal(str(entry.output_cost_per_1k)),
        as_of=entry.effective_date,
        pricing_manifest_version=table.schema_version,
        source="pricing_manifest",
    )
