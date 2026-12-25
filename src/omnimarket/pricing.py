# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Manifest-backed pricing lookup for cost savings estimation.

Loads the canonical pricing manifest from omnibase_infra once and caches it
for the process lifetime. All cost estimates against the Claude baseline should
use this module rather than hardcoded token prices.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from omnibase_core.models.delegation.wire import (
    EnumTierCostType,
    ModelDelegationConfig,
    ModelPremiumCounterfactual,
    ModelTierCost,
)
from omnibase_infra.models.pricing.model_pricing_entry import ModelPricingEntry
from omnibase_infra.models.pricing.model_pricing_table import ModelPricingTable
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers import model_binding_reader as _bindings
from omnimarket.models import model_tenant_routing_overlay_backend as _overlay
from omnimarket.models.baseline_fallback import (
    BaselineSelectionCase,
    configured_or_most_used,
)

logger = logging.getLogger(__name__)

# Canonical routing-tier registry — the single source for each tier's typed
# cost model (OMN-13234). The projection's actual-cost recompute resolves the
# serving tier's ModelTierCost by name from here so the persisted cost_usd is a
# MEASUREMENT (tier rate x measured tokens), not the hardcoded 0.0 the workflow
# handler currently emits on the durable event.
ROUTING_TIERS_YAML = Path(__file__).resolve().parent / "configs" / "routing_tiers.yaml"

# The baseline and the frontier comparison models are declared in
# configs/model_bindings.v1.yaml (OMN-21805); this module names no model.
DEFAULT_BASELINE_MODEL = _bindings.model_binding("pricing_baseline_model")
DEFAULT_FRONTIER_COMPARISON_MODELS: tuple[str, ...] = tuple(
    _bindings.model_binding_section("frontier_comparison_models")
)


@functools.cache
def _load_table() -> ModelPricingTable:
    try:
        return ModelPricingTable.from_yaml()
    except Exception as exc:
        logger.warning(
            "Failed to load pricing manifest: %s — falling back to zero table", exc
        )
        return ModelPricingTable.from_dict({"schema_version": "0", "models": {}})


def get_manifest_version_int() -> int:
    """Return the major version of the pricing manifest as an integer.

    The manifest schema_version is a semver string (e.g. "1.0.0"). The DB
    column and event field both store an int, so we return the major component.
    Returns 0 if the version cannot be parsed.
    """
    raw = _load_table().schema_version
    try:
        return int(raw.split(".")[0])
    except (ValueError, IndexError):
        return 0


class BaselineModelSelection(BaseModel):
    """Resolved baseline and the reason it was selected."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    selection_case: BaselineSelectionCase
    state: Literal["RESOLVED", "BASELINE_UNRESOLVED"]
    pricing_manifest_version: int


def resolve_baseline_model(
    *,
    overlay: object,
    store: object,
    session_model: str | None = None,
    history: Mapping[str, int] | None = None,
) -> BaselineModelSelection:
    """Session model, configured, most used in ``history``, else the fixed default."""
    model = (session_model or "").strip()
    selection_case: BaselineSelectionCase = "session_model"
    if not model:
        model, selection_case = configured_or_most_used(overlay, store, history) or (
            DEFAULT_BASELINE_MODEL,
            "fixed_default",
        )
    state: Literal["RESOLVED", "BASELINE_UNRESOLVED"] = (
        "RESOLVED"
        if _load_table().get_entry(model) is not None
        else "BASELINE_UNRESOLVED"
    )
    return BaselineModelSelection(
        model=model,
        selection_case=selection_case,
        state=state,
        pricing_manifest_version=get_manifest_version_int(),
    )


def estimate_baseline_cost_usd(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    baseline_model: str = DEFAULT_BASELINE_MODEL,
) -> float | None:
    """Estimate the USD cost of running prompt+completion against the baseline model.

    Uses the canonical pricing manifest. Returns None if the baseline model is
    not in the manifest so callers cannot report fabricated savings.
    """
    table = _load_table()
    estimate = table.estimate_cost(baseline_model, prompt_tokens, completion_tokens)
    if estimate.estimated_cost_usd is None:
        logger.debug(
            "Baseline model %r not in pricing manifest; savings are unresolved",
            baseline_model,
        )
        return None
    return float(estimate.estimated_cost_usd)


def estimate_baseline_savings_usd(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    actual_cost_usd: float,
    baseline_model: str,
) -> float | None:
    """The one saving figure a completed delegation reports (OMN-17427).

    ``counterfactual(baseline_model) - actual``, floored at zero and rounded to
    the micro-dollar. The receipt and the ``delegation_events`` evidence row both
    take their ``cost_savings_usd`` from this function over the same tokens, the
    same actual cost and the same resolved baseline, so one run can never state
    two savings under one name. ``None`` when the baseline has no price in the
    manifest: unresolved is not a zero.
    """
    counterfactual_cost_usd = estimate_baseline_cost_usd(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        baseline_model=baseline_model,
    )
    if counterfactual_cost_usd is None:
        return None
    return round(max(counterfactual_cost_usd - actual_cost_usd, 0.0), 6)


class ModelBaselineSavings(BaseModel):
    """One delegated run's savings against its resolved baseline (OMN-17427).

    The single computation both the local evidence row and the receipt read.
    ``savings_usd`` is ``None`` when the baseline has no manifest price, never a
    stand-in zero. ``premium_counterfactual`` pins the price the saving was
    derived from, so the row can be re-audited from what it stores.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline: BaselineModelSelection
    savings_usd: float | None
    premium_counterfactual: ModelPremiumCounterfactual | None


def compute_baseline_savings(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    actual_cost_usd: float,
    session_model: str = "",
) -> ModelBaselineSavings:
    """Resolve the baseline and state the saving against it, once.

    A local run has no overlay or store in hand, so the baseline is the
    session-named model, the ONEX home's configured one, or the manifest
    default, exactly as the receipt resolves it for the same run.
    """
    baseline = resolve_baseline_model(overlay={}, store={}, session_model=session_model)
    if baseline.state == "BASELINE_UNRESOLVED":
        return ModelBaselineSavings(
            baseline=baseline, savings_usd=None, premium_counterfactual=None
        )
    return ModelBaselineSavings(
        baseline=baseline,
        savings_usd=estimate_baseline_savings_usd(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            actual_cost_usd=actual_cost_usd,
            baseline_model=baseline.model,
        ),
        premium_counterfactual=build_premium_counterfactual(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            premium_model=baseline.model,
        ),
    )


def estimate_frontier_costs_usd(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    model_ids: tuple[str, ...] = DEFAULT_FRONTIER_COMPARISON_MODELS,
) -> dict[str, float]:
    """Estimate counterfactual costs for configured frontier comparison models."""
    table = _load_table()
    estimates: dict[str, float] = {}
    for model_id in model_ids:
        estimate = table.estimate_cost(model_id, prompt_tokens, completion_tokens)
        if estimate.estimated_cost_usd is not None:
            estimates[model_id] = float(estimate.estimated_cost_usd)
    return estimates


def build_premium_counterfactual(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    premium_model: str = DEFAULT_BASELINE_MODEL,
    measured: bool = False,
    pricing_source: str = "pricing_manifest",
) -> ModelPremiumCounterfactual | None:
    """Build the pinned premium counterfactual for one delegated task (OMN-13355).

    Resolves the premium model's pinned per-1k input/output price and the
    ``effective_date`` (carried as ``as_of``) from the canonical pricing manifest,
    then computes the counterfactual cost with Decimal precision so the saving
    (counterfactual - actual) is auditable and recomputable from the persisted
    provenance. There is NO live premium API call.

    Returns ``None`` when the premium model is absent from the manifest (e.g. an
    empty test table) — the carrying event then records ``premium_counterfactual``
    as ``None`` rather than a placeholder.
    """
    entry: ModelPricingEntry | None = _load_table().get_entry(premium_model)
    if entry is None:
        logger.debug(
            "Premium model %r not in pricing manifest; no counterfactual emitted",
            premium_model,
        )
        return None

    price_in = Decimal(str(entry.input_cost_per_1k))
    price_out = Decimal(str(entry.output_cost_per_1k))
    counterfactual_cost = (
        price_in * Decimal(prompt_tokens) + price_out * Decimal(completion_tokens)
    ) / Decimal("1000")
    return ModelPremiumCounterfactual(
        model=premium_model,
        price_in_per_1k=price_in,
        price_out_per_1k=price_out,
        as_of=entry.effective_date,
        tokens_in=prompt_tokens,
        tokens_out=completion_tokens,
        counterfactual_cost_usd=counterfactual_cost,
        pricing_source=pricing_source,
        measured=measured,
    )


class ModelTierCostResult(BaseModel):
    """Outcome of computing one delegated task's actual cost under a typed tier
    cost model (OMN-13234).

    - ``cash_cost_usd`` is the actual dollar the tenant pays for this call. It is
      what the projection persists as ``actual_cost_usd`` and subtracts from the
      premium counterfactual to get honest savings.
    - ``headroom_consumed_usd`` is the monthly-budget drawdown for ``budgeted``
      tiers (the accounting cost of in-budget tokens). It is 0 for
      free_local/metered and for the over-cap overage portion.
    - ``measurement_source`` records how the figure was derived, mirrored to the
      projection row for audit (free_local | metered | budgeted_in_budget |
      budgeted_overage | budgeted_split | no_cost_model).
    """

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    cash_cost_usd: float = Field(default=0.0, ge=0.0)
    headroom_consumed_usd: float = Field(default=0.0, ge=0.0)
    measurement_source: str = Field(default="")


def compute_tier_cost_usd(
    *,
    cost: ModelTierCost | None,
    prompt_tokens: int,
    completion_tokens: int,
    remaining_budget_usd: float | None = None,
) -> ModelTierCostResult:
    """Compute the actual cost of one delegated task under a typed tier cost model.

    Deterministic and side-effect free (the budget store owns the headroom
    mutation; this function only reports the drawdown). Semantics per
    EnumTierCostType:

    - ``free_local`` → 0 cash, 0 headroom. The local-GPU compute_cost figure is
      computed separately by node_projection_llm_cost from GPU metrics; the
      delegation tier itself bills nothing.
    - ``metered`` → cash = rate_per_1k_usd * total_tokens / 1000, no headroom.
    - ``budgeted`` → tokens covered by ``remaining_budget_usd`` headroom cost 0
      cash (the cap is already paid) and draw down headroom at
      ``rate_per_1k_usd``; tokens past the cap bill cash at
      ``overage_rate_per_1k_usd``. ``remaining_budget_usd`` None means unknown
      headroom → treated as fully exhausted (everything is overage), the
      conservative honest choice.

    ``cost`` None means the tier has not been migrated to the typed model; the
    caller should fall back to the legacy flat ``cost_per_1k_tokens`` path.
    """
    if cost is None:
        return ModelTierCostResult(measurement_source="no_cost_model")

    total_tokens = prompt_tokens + completion_tokens

    if cost.cost_type is EnumTierCostType.FREE_LOCAL:
        return ModelTierCostResult(measurement_source="free_local")

    if cost.cost_type is EnumTierCostType.METERED:
        cash = round(cost.rate_per_1k_usd * total_tokens / 1000.0, 10)
        return ModelTierCostResult(cash_cost_usd=cash, measurement_source="metered")

    # BUDGETED: draw down monthly headroom first, then bill overage.
    in_budget_cost = round(cost.rate_per_1k_usd * total_tokens / 1000.0, 10)
    headroom = float("inf") if remaining_budget_usd is None else remaining_budget_usd
    # remaining_budget_usd None == unknown headroom -> conservative: no headroom.
    if remaining_budget_usd is None:
        headroom = 0.0

    if in_budget_cost <= headroom:
        # Fully inside the cap: 0 cash, draw down headroom by the accounting cost.
        return ModelTierCostResult(
            cash_cost_usd=0.0,
            headroom_consumed_usd=in_budget_cost,
            measurement_source="budgeted_in_budget",
        )

    if headroom <= 0.0:
        # No headroom left: every token is overage.
        cash = round(cost.overage_rate_per_1k_usd * total_tokens / 1000.0, 10)
        return ModelTierCostResult(
            cash_cost_usd=cash,
            measurement_source="budgeted_overage",
        )

    # Split: part inside the cap (headroom-priced 0 cash), part overage. Allocate
    # tokens proportionally to the headroom fraction at the accounting rate.
    if cost.rate_per_1k_usd > 0.0:
        in_budget_tokens = int(headroom * 1000.0 / cost.rate_per_1k_usd)
    else:
        in_budget_tokens = total_tokens
    in_budget_tokens = min(in_budget_tokens, total_tokens)
    overage_tokens = total_tokens - in_budget_tokens
    cash = round(cost.overage_rate_per_1k_usd * overage_tokens / 1000.0, 10)
    consumed = round(cost.rate_per_1k_usd * in_budget_tokens / 1000.0, 10)
    return ModelTierCostResult(
        cash_cost_usd=cash,
        headroom_consumed_usd=consumed,
        measurement_source="budgeted_split",
    )


@functools.cache
def _load_routing_config() -> ModelDelegationConfig:
    """Load + cache the canonical routing-tier registry for the process lifetime.

    Returns an empty config (no tiers) if the file is missing or unparsable so
    the recompute path fails open to ``no_cost_model`` rather than raising at the
    projection boundary — a missing tier registry must not drop a delegation row.
    """
    try:
        from omnimarket.nodes.node_delegation_routing_reducer.models.model_delegation_config import (
            parse_delegation_config_yaml,
        )

        return parse_delegation_config_yaml(ROUTING_TIERS_YAML.read_text())
    except Exception as exc:
        logger.warning(
            "Failed to load routing_tiers.yaml for cost recompute: %s — "
            "actual cost will fall back to no_cost_model",
            exc,
        )
        return ModelDelegationConfig(tiers=())


def resolve_tier_cost(tier_name: str) -> ModelTierCost | None:
    """Resolve a tier's typed ModelTierCost by name from the routing registry.

    None means the tier is absent from the registry OR has not been migrated to
    the typed cost model — the caller treats that as ``no_cost_model``, and a
    ceiling reader as "tier not budgeted" (skip). The tenant overlay tier always
    resolves to None, whatever the registry declares (OMN-24874).
    """
    # OMN-24874: the tenant overlay tier is the customer's own key, never the
    # platform's spend, so it resolves to None and never draws a ceiling.
    if not tier_name or tier_name == _overlay.TENANT_OVERLAY_TIER_NAME:
        return None
    return next((t.cost for t in _load_routing_config().tiers if t.name == tier_name), None)  # fmt: skip


@functools.cache
def _load_backend_tiers() -> dict[str, tuple[str, ...]]:
    """Map each ``backend_id`` to the names of the tiers that declare it.

    Read from the raw registry YAML, not the parsed config: parsing leaves out a
    local rung whose window this process does not declare, and a backend's price
    does not depend on that. Fails open to ``{}``, like the registry load.
    """
    try:
        raw = yaml.safe_load(ROUTING_TIERS_YAML.read_text())
        declared: dict[str, tuple[str, ...]] = {}
        for tier in raw["tiers"]:
            for model in tier.get("models") or ():
                backend_id = model["backend_id"]
                declared[backend_id] = (*declared.get(backend_id, ()), tier["name"])
        return declared
    except Exception as exc:
        logger.warning(
            "Failed to read backend declarations from routing_tiers.yaml: %s — "
            "a backend-id route will price as no_cost_model",
            exc,
        )
        return {}


def resolve_route_cost(route: str) -> ModelTierCost | None:
    """Resolve the cost of a served route: a tier name or a backend id.

    A backend id takes the cost of the tier or tiers that declare it. None when
    no tier declares it or the declaring tiers disagree (a tier with no cost model
    disagrees with a priced one).
    """
    direct = resolve_tier_cost(route)
    if direct is not None:
        return direct
    costs = [resolve_tier_cost(name) for name in _load_backend_tiers().get(route, ())]
    if not costs or any(cost != costs[0] for cost in costs):
        return None
    return costs[0]


class ModelActualCostMeasurement(BaseModel):
    """Measured actual cost of one delegated task plus its audit provenance
    (OMN-13355).

    The projection persists ``cost_usd`` from ``cash_cost_usd`` (a MEASUREMENT:
    the serving tier's typed cost model applied to the measured token counts —
    never the hardcoded 0.0 the workflow handler emits on the durable event) and
    ``cost_savings_usd`` from ``cost_savings_usd`` (the pinned premium
    counterfactual minus that measured actual). ``cost_tier_type``,
    ``cost_tier_name`` and ``cost_measurement_source`` are the provenance the
    recompute validator asserts: a row whose savings is real carries a non-empty
    ``cost_measurement_source`` proving HOW the actual cost was derived.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cash_cost_usd: float = Field(default=0.0, ge=0.0)
    cost_savings_usd: float = Field(default=0.0)
    headroom_consumed_usd: float = Field(default=0.0, ge=0.0)
    cost_tier_type: str = Field(default="")
    cost_tier_name: str = Field(default="")
    cost_measurement_source: str = Field(default="")


def recompute_actual_cost_and_savings(
    *,
    tier_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    premium_counterfactual: ModelPremiumCounterfactual | None,
    remaining_budget_usd: float | None = None,
) -> ModelActualCostMeasurement:
    """Recompute a delegated task's MEASURED actual cost and honest savings.

    This is the OMN-13355 wiring: the workflow handler emits a durable event with
    ``cost_usd`` hardcoded to 0.0, so a saving computed as
    ``counterfactual - cost_usd`` is really ``counterfactual - 0`` — the full
    counterfactual, overstated by the tier's real (non-zero, for metered/budgeted
    overage) cost. This function resolves the serving tier's typed cost model
    (OMN-13234) from the canonical routing registry, prices the measured tokens
    through it, and computes

        cost_savings_usd = counterfactual_cost_usd - cash_cost_usd

    so the persisted saving is ``premium_counterfactual - real_actual``, not
    ``counterfactual - 0``. Deterministic and side-effect free (the budget store
    owns headroom mutation; this only reports the drawdown). When the premium
    counterfactual is absent the saving is 0.0 (no auditable baseline to subtract
    against) but the actual-cost measurement + provenance are still produced.
    """
    cost = resolve_tier_cost(tier_name)
    tier_result = compute_tier_cost_usd(
        cost=cost,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        remaining_budget_usd=remaining_budget_usd,
    )
    tier_type = cost.cost_type.value if cost is not None else ""
    if premium_counterfactual is None:
        savings = 0.0
    else:
        savings = float(
            premium_counterfactual.counterfactual_cost_usd
            - Decimal(str(tier_result.cash_cost_usd))
        )
    return ModelActualCostMeasurement(
        cash_cost_usd=tier_result.cash_cost_usd,
        cost_savings_usd=savings,
        headroom_consumed_usd=tier_result.headroom_consumed_usd,
        cost_tier_type=tier_type,
        cost_tier_name=tier_name,
        cost_measurement_source=tier_result.measurement_source,
    )


__all__: list[str] = [
    "DEFAULT_BASELINE_MODEL",
    "DEFAULT_FRONTIER_COMPARISON_MODELS",
    "ROUTING_TIERS_YAML",
    "ModelActualCostMeasurement",
    "ModelBaselineSavings",
    "ModelTierCostResult",
    "build_premium_counterfactual",
    "compute_baseline_savings",
    "compute_tier_cost_usd",
    "estimate_baseline_cost_usd",
    "estimate_baseline_savings_usd",
    "estimate_frontier_costs_usd",
    "get_manifest_version_int",
    "recompute_actual_cost_and_savings",
    "resolve_route_cost",
    "resolve_tier_cost",
]
