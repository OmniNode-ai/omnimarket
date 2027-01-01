# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC7: the free routes the views name are the registry's free_local tiers.

The savings and routing views (SQLite revisions and Postgres migration 103) name
the free_local tiers as a literal, since a view revision is applied once and
never edited. This fails when routing_tiers.yaml declares a different set, so a
changed registry gets a new view revision instead of a silent disagreement
between the views and priced_spend.
"""

from __future__ import annotations

import re
from importlib.resources import files

import pytest
from omnibase_core.enums.enum_tier_cost_type import EnumTierCostType

from omnimarket.pricing import _load_routing_config

_VIEWS = (
    (
        "omnimarket.nodes.node_projection_savings",
        "sqlite/delegation_savings_view_free_runs_zero.sql",
    ),
    (
        "omnimarket.nodes.node_projection_delegation",
        "sqlite/delegation_model_routing_view_v7.sql",
    ),
    (
        "omnimarket.nodes.node_projection_savings",
        "migrations/106_savings_views_exclude_experiment.sql",
    ),
    # AC38 revisions (2026-12-24): each still names the free routes.
    (
        "omnimarket.nodes.node_projection_savings",
        "sqlite/delegation_savings_view_free_model_zero.sql",
    ),
    (
        "omnimarket.nodes.node_projection_delegation",
        "sqlite/delegation_model_routing_view_v8.sql",
    ),
    (
        "omnimarket.nodes.node_projection_savings",
        "migrations/104_delegation_savings_free_model_zero.sql",
    ),
    # OMN-27499: the newest shared savings view still names them.
    (
        "omnimarket.nodes.node_projection_savings",
        "migrations/107_delegation_savings_byok_price.sql",
    ),
    # OMN-28963: the savings view restated with the customer comparison.
    (
        "omnimarket.nodes.node_projection_savings",
        "migrations/108_savings_views_match_experiment_by_customer.sql",
    ),
    # OMN-26688 AC3 revisions, of the local store only.
    (
        "omnimarket.nodes.node_projection_savings",
        "sqlite/delegation_savings_view_recorded_price.sql",
    ),
    (
        "omnimarket.nodes.node_projection_delegation",
        "sqlite/delegation_model_routing_view_v9.sql",
    ),
    (
        "omnimarket.nodes.node_projection_savings",
        "sqlite/delegation_savings_view_other_model_answered.sql",
    ),
    (
        "omnimarket.nodes.node_projection_delegation",
        "sqlite/delegation_model_routing_view_v10.sql",
    ),
)
_LIST = re.compile(r"cost_tier_name, ''\)\)\) IN \(([^)]*)\)")


def _registry_free_tiers() -> set[str]:
    return {
        t.name
        for t in _load_routing_config().tiers
        if t.cost is not None and t.cost.cost_type is EnumTierCostType.FREE_LOCAL
    }


def test_the_registry_declares_free_local_tiers() -> None:
    """Positive control: an empty registry set would make the comparison below vacuous."""
    assert "local" in _registry_free_tiers()


@pytest.mark.parametrize(("package", "resource"), _VIEWS)
def test_each_view_names_exactly_the_registry_free_tiers(
    package: str, resource: str
) -> None:
    sql = files(package).joinpath(resource).read_text(encoding="utf-8")
    lists = _LIST.findall(sql)
    assert lists, f"{resource} names no free tier list"
    for listed in lists:
        named = {name.strip().strip("'") for name in listed.split(",")}
        assert named == _registry_free_tiers(), resource
