# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which overlay ids the store read never calls stale for age: the ones the settings contract declares ``loader_asserted: false`` (OMN-28011).

No loader asserts such an overlay, so its record is as old as the last set and the age bound says nothing about it. The set handler
already skips the live-age bound for it; the read policy takes the same exemption from the same declaration, so there is no second list.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from importlib import resources
from typing import Any

import yaml

from omnimarket.models.overlay_store import ModelOverlayReadPolicy
from omnimarket.models.overlay_store.model_overlay_store import overlay_id_covered

_SET_NODE = "node_overlay_setting_set_effect"


@lru_cache(maxsize=1)
def _declared_contract() -> Mapping[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{_SET_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    contract: Mapping[str, Any] = yaml.safe_load(text)
    return contract


def loader_unasserted_ids(contract: Mapping[str, Any] | None = None) -> frozenset[str]:
    """The overlay ids whose every declared setting carries ``loader_asserted: false``; the set node's own contract unless one is given."""
    rows = (contract or _declared_contract()).get("settable_settings", ())
    asserted = {r["overlay_id"] for r in rows if r.get("loader_asserted", True)}
    unasserted = {r["overlay_id"] for r in rows if not r.get("loader_asserted", True)}
    return frozenset(unasserted - asserted)


def with_declared_age_exemption(
    policies: Mapping[str, ModelOverlayReadPolicy], exempt_ids: frozenset[str]
) -> dict[str, ModelOverlayReadPolicy]:
    """The policies with ``age_exempt`` set on each id in ``exempt_ids``, or of a declared family whose prefix is in it;
    every other policy as it stands."""
    families = tuple(
        str(row["overlay_id"])
        for row in _declared_contract().get("settable_settings", ())
        if row.get("family") and row["overlay_id"] in exempt_ids
    )
    return {
        overlay_id: (
            policy.model_copy(update={"age_exempt": True})
            if (
                overlay_id in exempt_ids
                or any(overlay_id_covered(p, True, overlay_id) for p in families)
            )
            and not policy.age_exempt
            else policy
        )
        for overlay_id, policy in policies.items()
    }


__all__ = ["loader_unasserted_ids", "with_declared_age_exemption"]
