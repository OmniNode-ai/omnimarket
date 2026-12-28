# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Bind the routing overlay's local endpoints onto a resolved backend list (OMN-23871).

A deployment's local rung is a GPU backend served on the machine itself. Its
complete endpoint and the model it serves are deployment facts, so they are
declared in the delegation routing overlay (``local_endpoints``) and bound by
both bifrost loaders onto the routing contract's local backends: an override
row sets the endpoint and served model of the contract backend of that id, and
a machine with no machine-local ``bifrost_overrides.yaml`` still resolves the
local rung.

Because this declaration is applied after the machine-local overlay, the field
provenance built from the contract and that overlay is re-attributed here for
every field a local endpoint row states (OMN-21313).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.models.delegation.model_bifrost_overlay_provenance import (
    EnumBifrostFieldSource,
    ModelBifrostFieldProvenance,
    ModelBifrostOverlayProvenance,
)

#: How a local endpoint row is attributed in refusals and provenance (OMN-23871).
LOCAL_ENDPOINTS_OVERLAY_SOURCE = "DELEGATION_ROUTING_OVERLAY_PATH local_endpoints"


def bind_local_endpoint_backends(
    backends: Sequence[Mapping[str, Any]],
    *,
    provider_rules: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Return ``backends`` with the routing overlay's local endpoints bound.

    An override row sets the ``endpoint_url`` and ``model_name`` (and any other
    key it states) on the contract backend of that id; an unknown id adds a
    complete backend, proven complete by ``validate_overlay_added_backends``.
    The overlay's declaration wins over a machine-local
    ``bifrost_overrides.yaml`` because it is applied after it; an absent
    section appends nothing and changes nothing.
    """
    # Imported here: the canonical bifrost loader imports this module, so a
    # module-level import back into it would be a cycle.
    from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
        deep_merge_bifrost_delegation_config,
        reject_backends_off_a_declared_provider_surface,
        validate_overlay_added_backends,
    )

    merged = [dict(b) for b in backends]
    rows = load_delegation_routing_overlay().local_endpoint_backend_rows()
    if not rows:
        return merged
    contract_ids = {str(b.get("backend_id")) for b in merged}
    for row in rows:
        if row["backend_id"] not in contract_ids:
            # An added contract row states these keys even when null (OMN-17099).
            row.setdefault("secret_ref", None)
            row.setdefault("endpoint_url", None)
    validate_overlay_added_backends(
        merged, rows, overlay_source=LOCAL_ENDPOINTS_OVERLAY_SOURCE
    )
    result = deep_merge_bifrost_delegation_config(
        {"backends": merged}, {"backends": rows}
    )["backends"]
    reject_backends_off_a_declared_provider_surface(
        result, provider_rules, source=LOCAL_ENDPOINTS_OVERLAY_SOURCE
    )
    return list(result)


def with_local_endpoint_provenance(
    provenance: ModelBifrostOverlayProvenance,
) -> ModelBifrostOverlayProvenance:
    """Return ``provenance`` naming the local endpoints for the fields they supply.

    :func:`bind_local_endpoint_backends` writes each row over the contract and
    the machine-local overlay, so a field a row states is attributed to
    ``local_endpoints`` whatever supplied it underneath. A field no row states
    keeps its record. ``shadowed_value`` stays the value the committed contract
    declared, when it declared one.
    """
    records: dict[tuple[str, str], ModelBifrostFieldProvenance] = {
        (record.backend_id, record.field_name): record for record in provenance.fields
    }
    for row in load_delegation_routing_overlay().local_endpoint_backend_rows():
        backend_id = str(row["backend_id"])
        for field_name, value in row.items():
            if field_name == "backend_id":
                continue
            below = records.get((backend_id, field_name))
            committed: str | None = None
            if below is not None:
                committed = (
                    below.value
                    if below.source is EnumBifrostFieldSource.COMMITTED_CONTRACT
                    else below.shadowed_value
                )
            records[(backend_id, field_name)] = ModelBifrostFieldProvenance(
                backend_id=backend_id,
                field_name=field_name,
                value=str(value),
                source=EnumBifrostFieldSource.OVERLAY,
                source_ref=LOCAL_ENDPOINTS_OVERLAY_SOURCE,
                shadowed_value=committed,
                shadowed_source_ref=(
                    provenance.contract_source if committed is not None else None
                ),
            )
    return provenance.model_copy(update={"fields": tuple(records.values())})


def declared_endpoint_source(
    provenance: ModelBifrostOverlayProvenance, backend_id: str, endpoint_url: str
) -> str:
    """Name the declaration that supplied the ``endpoint_url`` a rung calls.

    ``local_endpoints``, ``bifrost_overlay`` (the overlay file or store key) or
    ``committed_contract``; empty when no record states exactly this URL. The
    names carry no path, so a receipt never publishes a local file location.
    """
    record = provenance.source_for(backend_id, "endpoint_url")
    if record is None or record.value != endpoint_url:
        return ""
    if record.source is EnumBifrostFieldSource.COMMITTED_CONTRACT:
        return "committed_contract"
    if record.source_ref == LOCAL_ENDPOINTS_OVERLAY_SOURCE:
        return "local_endpoints"
    return "bifrost_overlay"


__all__: list[str] = [
    "LOCAL_ENDPOINTS_OVERLAY_SOURCE",
    "bind_local_endpoint_backends",
    "declared_endpoint_source",
    "with_local_endpoint_provenance",
]
