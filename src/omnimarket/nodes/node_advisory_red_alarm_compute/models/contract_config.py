# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the declared cause rules and threshold from the node's packaged contract.

They are the request's defaults: the handler takes its rules as input and reads
no file.
"""

from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
from typing import Any

import yaml

_PACKAGE = "omnimarket.nodes.node_advisory_red_alarm_compute"


@lru_cache(maxsize=1)
def declared_config() -> dict[str, Any]:
    """The contract's ``config.advisory_red_alarm`` block."""
    contract = yaml.safe_load(
        files(_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    )
    config: dict[str, Any] = contract["config"]["advisory_red_alarm"]
    return config
