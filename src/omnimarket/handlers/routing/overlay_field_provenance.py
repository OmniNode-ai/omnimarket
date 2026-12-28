# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Which authority supplied each bifrost backend field (OMN-18670).

Pure compute over the committed contract's and the overlay's backend rows. Both
bifrost loaders call it through the canonical loader module, which re-exports it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from omnimarket.models.delegation.model_bifrost_overlay_provenance import (
    EnumBifrostFieldSource,
    ModelBifrostFieldProvenance,
    ModelBifrostOverlayProvenance,
)


def build_overlay_field_provenance(
    committed_backends: Sequence[Any],
    overlay_backends: Sequence[Any],
    *,
    contract_source: str,
    overlay_source: str | None,
) -> ModelBifrostOverlayProvenance:
    """Record, per backend field, WHICH authority supplied the resolved value.

    Pure compute over two already-read YAML backend lists — no filesystem, no
    environment, no logging. It mirrors the field-by-field merge both loaders
    perform, so the record describes the config those loaders actually resolve
    rather than a reconstruction of it.

    A field is attributed to the OVERLAY when the overlay row for that
    ``backend_id`` carries the key at all, and to the COMMITTED CONTRACT
    otherwise. When the overlay carries a key the committed contract had
    already declared with a non-null value, the committed value is recorded as
    ``shadowed_value`` — which is what makes the override nameable downstream.

    The distinction that matters is null-vs-declared, and the committed
    contract draws it deliberately: it leaves ``endpoint_url`` null so a site
    overlay can supply the local endpoint, and it declares ``model_name`` so
    the attribution guard has something to reconcile against. Filling a null is
    the documented bootstrap fallback; writing over a declared value is not: the
    architecture tutorial calls an on-disk overlay file "a bootstrap fallback
    only — used when nothing higher resolves and only with logged provenance".

    Args:
        committed_backends: ``backends`` entries from the committed contract.
        overlay_backends: ``backends`` entries from the active overlay, empty
            when no overlay was merged.
        contract_source: path of the committed contract, carried verbatim into
            messages.
        overlay_source: path or store key of the overlay, or None when no
            overlay was merged at all (the deployed-pod case).

    An overlay row naming a ``backend_id`` the committed contract does NOT
    declare ADDS a backend (OMN-17099). Every one of its fields is attributed
    to the overlay with no shadowed value — there is no committed value to
    shadow — and those records follow the committed ones, in overlay order,
    matching where both merge paths append the added backend.

    Returns:
        A :class:`ModelBifrostOverlayProvenance` covering every field of every
        backend the committed contract declares, in contract order, followed by
        every field of every overlay-added backend, in overlay order.
    """
    overlay_by_id: dict[str, Mapping[str, Any]] = {
        row["backend_id"]: row
        for row in overlay_backends
        if isinstance(row, Mapping) and "backend_id" in row
    }

    records: list[ModelBifrostFieldProvenance] = []
    for committed in committed_backends:
        if not isinstance(committed, Mapping) or "backend_id" not in committed:
            continue
        backend_id = str(committed["backend_id"])
        overlay_row = overlay_by_id.get(backend_id, {})
        for field_name in (*committed.keys(), *overlay_row.keys()):
            if field_name == "backend_id":
                continue
            if any(
                r.backend_id == backend_id and r.field_name == field_name
                for r in records
            ):
                continue
            committed_value = committed.get(field_name)
            if field_name in overlay_row:
                overlay_value = overlay_row[field_name]
                shadowed = (
                    _render(committed_value) if committed_value is not None else None
                )
                records.append(
                    ModelBifrostFieldProvenance(
                        backend_id=backend_id,
                        field_name=str(field_name),
                        value=_render(overlay_value),
                        source=EnumBifrostFieldSource.OVERLAY,
                        # ``overlay_source`` cannot be None here: a row only
                        # reaches ``overlay_by_id`` when an overlay was merged.
                        source_ref=overlay_source or "<overlay>",
                        shadowed_value=shadowed,
                        shadowed_source_ref=(
                            contract_source if shadowed is not None else None
                        ),
                    )
                )
                continue
            records.append(
                ModelBifrostFieldProvenance(
                    backend_id=backend_id,
                    field_name=str(field_name),
                    value=_render(committed_value),
                    source=EnumBifrostFieldSource.COMMITTED_CONTRACT,
                    source_ref=contract_source,
                )
            )

    committed_ids = {
        str(row["backend_id"])
        for row in committed_backends
        if isinstance(row, Mapping) and "backend_id" in row
    }
    for backend_id, overlay_row in overlay_by_id.items():
        if str(backend_id) in committed_ids:
            continue
        for field_name, overlay_value in overlay_row.items():
            if field_name == "backend_id":
                continue
            records.append(
                ModelBifrostFieldProvenance(
                    backend_id=str(backend_id),
                    field_name=str(field_name),
                    value=_render(overlay_value),
                    source=EnumBifrostFieldSource.OVERLAY,
                    source_ref=overlay_source or "<overlay>",
                )
            )

    return ModelBifrostOverlayProvenance(
        contract_source=contract_source,
        overlay_source=overlay_source,
        fields=tuple(records),
    )


def _render(value: Any) -> str | None:
    """Render a YAML scalar for a provenance record; None stays None."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(value)


__all__: list[str] = ["build_overlay_field_provenance"]
