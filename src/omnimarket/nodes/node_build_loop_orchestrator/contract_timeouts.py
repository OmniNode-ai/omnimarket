# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The named time bounds the build-loop orchestrator's contract declares (OMN-28038)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)


def timeout_s(name: str) -> float:
    """The named time bound, in seconds, from the node's contract ``timeouts`` section.

    The contract carries every bound the runner puts on a call; the code holds none of its own,
    so a value is changed in the contract or its stored overlay and never by editing code.
    """
    timeouts = cast(
        "Mapping[str, float]",
        load_packaged_contract_section("node_build_loop_orchestrator", "timeouts"),
    )
    return float(timeouts[name])
