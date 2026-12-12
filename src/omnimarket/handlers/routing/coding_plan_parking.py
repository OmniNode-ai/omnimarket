"""Park backends an overlay left pointing at z.ai's Coding Plan surface (OMN-18925)."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

from omnimarket.handlers.routing.eval_arm_backends import with_eval_arm_backends

logger = logging.getLogger(__name__)

_CODING_PLAN_PATH_MARKER = "/api/coding/"


def park_coding_plan_backends(
    backends: Sequence[Mapping[str, Any]], *, source: str
) -> list[dict[str, Any]]:
    """Park every backend an overlay left pointing at z.ai's Coding Plan surface.

    OMN-18925. The Coding Plan's terms allow its quota only inside a supported
    tool (OMN-20173), so GLM is reached through Claude Code and never as a
    delegation rung. The committed contract parks ``cloud-glm`` and
    ``cloud-glm-5-3`` with a null endpoint, but a field-by-field overlay merge
    can write an endpoint back, which made the rung callable: a pinned run then
    spent 32 s on a call the plan's terms bar and read as a bare provider error.
    A parked backend (``endpoint_url`` None) is the shape every loader already
    skips, so the pin refuses by name instead of calling the plan. Applied to
    the MERGED result, like the provider-surface rejector, so one input class
    gives one outcome whichever loader a caller reached for.
    """
    parked: list[dict[str, Any]] = []
    for backend in backends:
        entry = dict(backend)
        url = entry.get("endpoint_url")
        if isinstance(url, str) and _CODING_PLAN_PATH_MARKER in urlparse(url).path:
            logger.warning(
                "delegation overlay %s binds backend %r to the GLM Coding Plan "
                "surface; that plan is usable only inside Claude Code, so the "
                "backend stays parked (OMN-18925)",
                source,
                entry.get("backend_id"),
            )
            entry["endpoint_url"] = None
        parked.append(entry)
    return parked


def park_coding_plan_in_config(
    data: Mapping[str, Any], *, source: str
) -> dict[str, Any]:
    """Return ``data`` with its backends passed through the parking rule."""
    return {
        **data,
        "backends": park_coding_plan_backends(
            data.get("backends") or [], source=source
        ),
    }


def with_overlay_backends(data: Mapping[str, Any], *, source: str) -> dict[str, Any]:
    """Park Coding Plan backends, then append the pinned-only eval arms."""
    return with_eval_arm_backends(park_coding_plan_in_config(data, source=source))
