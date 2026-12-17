# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The forwarder's workspace roots, resolved from the host's own declaration (OMN-27791).

The runtime bus forwarder finds the hosted lane's declaration from two roots. This probe resolves them with
``ModelWorkspaceRoots.resolve`` on a copy of the host environment with OMNIBASE_PATH, OMNI_HOME and
ONEX_WORKSPACE_CONFIG_ROOT removed, so only the host's declaration can supply them. WORKING only when the
declaration holds both roots and nothing stayed unresolved; otherwise NOT_WORKING with the places looked at.
A root's value never enters a row; only counts and the places looked do. It reads only.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.handlers.reading_text import reason_token
from omnimarket.models.model_host_reading import EnumHostProbe, ModelProbeReading
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_runtime_bus_forward_effect.models.model_workspace_roots import (
    OMNI_HOME_ENV,
    OMNIBASE_PATH_ENV,
    WORKSPACE_CONFIG_ROOT_ENV,
    ModelWorkspaceRoots,
)

_PROBE = EnumHostProbe.FORWARDER_ROOTS
_REMOVED = (OMNIBASE_PATH_ENV, OMNI_HOME_ENV, WORKSPACE_CONFIG_ROOT_ENV)
_BOTH = frozenset((OMNIBASE_PATH_ENV, WORKSPACE_CONFIG_ROOT_ENV))


def read_forwarder_roots(environ: Mapping[str, str]) -> ModelProbeReading:
    """Resolve the forwarder's roots from the host declaration alone and map the result."""
    bare = {name: value for name, value in environ.items() if name not in _REMOVED}
    roots = ModelWorkspaceRoots.resolve(bare)
    working = set(roots.declared) >= _BOTH and not roots.looked
    reasons = (
        ("roots-declared-by-host",)
        if working
        else tuple(reason_token(line) for line in roots.looked)
        or ("roots-not-declared",)
    )
    return ModelProbeReading(
        probe=_PROBE,
        verdict=EnumReadingVerdict.WORKING
        if working
        else EnumReadingVerdict.NOT_WORKING,
        outcome=EnumReadingOutcome.READ,
        reasons=reasons,
        cells={
            "declared": str(len(roots.declared)),
            "unresolved": str(len(roots.looked)),
        },
    )
