# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The text ``cli_explain_routing`` prints about the merged delegation routing.

The per-key source report (OMN-18670), and the report of every self-served rung
with neither thinking off nor a thinking bound (OMN-28277).
"""

from __future__ import annotations

from omnimarket.handlers.delegation_sampling_reader import (
    read_model_sampling_settings,
)
from omnimarket.handlers.delegation_thinking_control import unbounded_thinking_rungs
from omnimarket.handlers.routing.backend_placement import load_bound_bifrost_placements
from omnimarket.handlers.routing.delegation_backend_resolution import (
    load_bifrost_backends_with_provenance,
)
from omnimarket.handlers.routing.routing_tiers_path import resolve_routing_tiers_path
from omnimarket.models.delegation.model_bifrost_overlay_provenance import (
    AUTHORITATIVE_BACKEND_FIELDS,
    ModelBifrostOverlayProvenance,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_delegation_config import (
    parse_placed_delegation_config,
)


def render_routing_report(provenance: ModelBifrostOverlayProvenance) -> str:
    """Render the per-key source report. Pure — takes a record, returns text."""
    lines: list[str] = [
        "merged delegation routing — per-key source (OMN-18670)",
        f"  committed contract : {provenance.contract_source}",
        f"  active overlay     : {provenance.overlay_source or '(none merged)'}",
        "",
    ]

    by_backend: dict[str, list[str]] = {}
    for field in provenance.fields:
        rendered = "null" if field.value is None else field.value
        marker = "  !! " if field.shadows_authoritative_field else "     "
        # Name the AUTHORITY KIND as well as the artifact. A bare path answers
        # "which file" but not "was this the contract or an override", and the
        # second question is the one an operator is actually asking when the
        # merged value disagrees with the repository.
        source = f"{field.source.value} {field.source_ref}"
        line = f"{marker}{field.field_name:<22} = {rendered!s:<48} <- {source}"
        if field.shadowed_value is not None:
            # SHADOWS is reserved for a field the committed contract OWNS —
            # the same set ``--fail-on-shadow`` counts. An overlay write over
            # any other declared field is an ordinary override and says so, so
            # the two cannot be confused by someone reading this output.
            verb = "SHADOWS" if field.shadows_authoritative_field else "overrides"
            line += (
                f"  [{verb} {field.shadowed_value!r} from {field.shadowed_source_ref}]"
            )
        by_backend.setdefault(field.backend_id, []).append(line)

    for backend_id, entries in by_backend.items():
        lines.append(f"backends[{backend_id}]")
        lines.extend(entries)
        lines.append("")

    unbound = provenance.unbound_local_backends()
    if unbound:
        lines.append(
            f"{len(unbound)} local backend(s) bound to an endpoint and no model "
            "(local_model_binding_missing; delegation refuses these at dispatch):"
        )
        for endpoint in unbound:
            lines.append(
                f"  - backends[{endpoint.backend_id}].model_name is null; its "
                f"endpoint {endpoint.value} was supplied by "
                f"{endpoint.source.value} {endpoint.source_ref}"
            )
        lines.append(
            "Set model_name to the id that endpoint's /v1/models serves, in the "
            "lane overlay that supplies the endpoint (the packaged contract "
            "leaves it null by design, OMN-17099).\n"
        )

    shadows = provenance.shadows()
    if not shadows:
        lines.append(
            "No overlay override of a committed authoritative field "
            f"({', '.join(sorted(AUTHORITATIVE_BACKEND_FIELDS))}). The overlay "
            "is acting as the bootstrap fallback it is documented to be."
        )
        return "\n".join(lines)

    lines.append(
        f"{len(shadows)} overlay override(s) of a field the committed contract "
        "declares:"
    )
    for shadow in shadows:
        lines.append(f"  - {shadow.describe()}")
    lines.append(
        "\nThe committed contract owns these fields. Remove the key from the "
        "overlay rather than repointing it — an overlay pin that agrees with "
        "the contract today silently reverts the next repoint on this host, "
        "which is how the 2026-09-18 delegation outage happened "
        "(OMN-18670; retire the overlay precedence path: OMN-17989)."
    )
    return "\n".join(lines)


def unbounded_thinking_report() -> tuple[str, int]:
    """The report on the ladder delegation resolves, and how many rungs it names."""
    backends = load_bifrost_backends_with_provenance()[0]
    uncovered = unbounded_thinking_rungs(
        parse_placed_delegation_config(
            resolve_routing_tiers_path().read_text(), load_bound_bifrost_placements()
        ),
        served_models={
            str(row["backend_id"]): str(row["model_name"])
            for row in backends
            if row.get("model_name")
        },
        scoped_sampling=lambda task_class, model: read_model_sampling_settings(
            task_class, model, class_wide=False, files=False
        ),
    )
    lines = [
        f"{len(uncovered)} self-served rung(s) with neither thinking off nor "
        "a thinking bound (OMN-28277)"
    ]
    lines.extend(
        f"  - {task_class} on {backend_id} ({model})"
        for task_class, backend_id, model in uncovered
    )
    if uncovered:
        lines.append(
            "Name delegation.code_budget class_sampling.<task class>@<model> "
            "with enable_thinking false or a thinking_token_budget."
        )
    return "\n".join(lines) + "\n", len(uncovered)


__all__ = ["render_routing_report", "unbounded_thinking_report"]
