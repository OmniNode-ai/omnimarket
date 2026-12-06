# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which failed tasks switch their model off at once (OMN-26620 AC115).

Two causes only: the provider refused the key, or the server could not be
reached. Both say something about the model itself, and a person who ran the
task would otherwise find the model still marked ready on the pages. A rate
limit, a slow answer, a missing credit or any other failure says nothing of the
kind and never marks a model.
"""

from __future__ import annotations

import re
from typing import Literal

from omnimarket.nodes.node_onex_setup_effect.cli_config_page import _cause

__all__ = ["marking_cause"]

MarkCause = Literal["key", "unreached"]

#: Delegation's own words for a server nobody answered (as delegate_plain_failure).
_UNREACHED = re.compile(
    r"health probe|no_rung_reachable|connection refused|connecterror|connect error"
    r"|could not connect"
)


def marking_cause(raw: str) -> MarkCause | None:
    """``"key"`` or ``"unreached"`` when ``raw``, the CLI's failure text, says so;
    ``None`` for anything else (a rate limit above all)."""
    text = " ".join(raw.split())
    cause = _cause(text)
    if cause == "key":
        return "key"
    if cause == "unreached":
        return "unreached"
    if cause == "unknown" and _UNREACHED.search(text.lower()):
        return "unreached"
    return None
