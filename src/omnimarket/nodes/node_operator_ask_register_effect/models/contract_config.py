# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the request defaults declared in the node's packaged contract (OMN-27725)."""

from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
from typing import Any

import yaml

_PACKAGE = "omnimarket.nodes.node_operator_ask_register_effect"


@lru_cache(maxsize=1)
def declared_config() -> dict[str, Any]:
    """The contract's ``config.operator_ask_register_write`` block."""
    contract = yaml.safe_load(
        files(_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    )
    config: dict[str, Any] = contract["config"]["operator_ask_register_write"]
    return config
