# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the publisher's settings validator to the same contracts as a live tick."""

from __future__ import annotations

from importlib.resources import files

import yaml

from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    load_runtime,
)
from omnimarket.nodes.node_factory_floor_publish_effect.models.model_factory_floor_cost_setting import (
    bind_cost_setting,
)


def _deadline_ms(module: str) -> int:
    contract = files(module).joinpath("contract.yaml").read_text(encoding="utf-8")
    deadline = yaml.safe_load(contract)["descriptor"]["timeout_ms"]
    if type(deadline) is not int or deadline <= 0:
        raise ValueError("cost_throughput must declare a positive timeout")
    return deadline


ModelFactoryFloorCostSetting = bind_cost_setting(load_runtime, _deadline_ms)
