# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26905 AC1: Qwen4-35B-A3B is the ordinary local rung, and the only one.

Operator ruling 2026-12-06: all local delegation routes to Qwen4-35B-A3B; the
Qwen3.8-27B and Inkling-2-Mini local rungs leave routing. The packaged routing
declares the rung (endpoint and served model arrive from the lane overlay), so
these tests read the packaged files: the rung exists, is not pin-only, is
bound to a declared local backend, and no other local rung is declared.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.validators.routing_tier_backend_bindability import (
    LANE_BOUND_LOCAL_BACKENDS,
    declared_backends,
    find_unbindable_tier_backends,
)

pytestmark = pytest.mark.unit

_CONFIGS = Path("src/omnimarket/configs")
_RUNG_ID = "Qwen4-35B-A3B"
_BACKEND = "local-primary"
_RETIRED_LOCAL = ("local-coder", "local-heavy-reasoning", "local-omnipc2-chat")


def _local_tier() -> dict[str, object]:
    tiers = yaml.safe_load((_CONFIGS / "routing_tiers.yaml").read_text("utf-8"))
    return next(t for t in tiers["tiers"] if t["name"] == "local")


def test_backend_is_declared_ordinary_local() -> None:
    backend = declared_backends()[_BACKEND]
    assert backend["tier"] == "local"
    assert backend.get("explicit_pin_only", False) is False
    # The Tailscale address is the overlay's, never the packaged file's.
    assert backend["endpoint_url"] is None
    assert backend["endpoint_url_env"]


def test_local_tier_carries_the_rung_and_only_that_rung() -> None:
    models = _local_tier()["models"]
    assert [m["id"] for m in models] == [_RUNG_ID]
    assert models[0]["backend_id"] == _BACKEND
    assert not models[0].get("explicit_pin_only", False)


def test_retired_local_rungs_are_not_declared() -> None:
    declared = set(declared_backends())
    assert not declared & set(_RETIRED_LOCAL)
    assert _BACKEND in LANE_BOUND_LOCAL_BACKENDS
    assert not LANE_BOUND_LOCAL_BACKENDS & set(_RETIRED_LOCAL)


def test_every_local_routing_rule_and_default_names_the_rung() -> None:
    data = yaml.safe_load((_CONFIGS / "bifrost_delegation.yaml").read_text("utf-8"))
    for rule in data["routing_rules"]:
        assert rule["backend_ids"] == [_BACKEND], rule["task_class"]
    assert data["default_backends"] == [_BACKEND]


def test_tier_backends_are_bindable() -> None:
    assert find_unbindable_tier_backends() == {}
