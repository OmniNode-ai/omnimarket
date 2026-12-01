# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26464: the batch ingest door is wired under the live dev package allowlist.

The dev runtime answered 404 on POST /v1/gateway/batch-ingest because discovery skipped this contract: it publishes
onex.evt.omniclaude.tool-executed.v1 and omniclaude is not in ONEX_ACTIVE_RUNTIME_PACKAGES on dev
(omnibase_infra,omnimarket). This drives the runtime's own parser and gate, with a control that drops the field.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from omnibase_infra.runtime.auto_wiring.discovery import (
    _contract_targets_active_runtime_packages,
    _parse_contract,
)
from omnibase_infra.utils.util_runtime_packages import (
    get_active_runtime_packages,
    is_runtime_topic_active,
)

from omnimarket.nodes.node_gateway_batch_ingest_effect import asgi

CONTRACT_PATH = Path(asgi.__file__).parent / "contract.yaml"
DEV_ACTIVE_PACKAGES = "omnibase_infra,omnimarket"


def _raw() -> dict:
    return yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))


def test_discovery_gate_wires_the_door_under_the_dev_allowlist() -> None:
    parsed = _parse_contract(
        contract_path=CONTRACT_PATH,
        entry_point_name="node_gateway_batch_ingest_effect",
        package_name="omnimarket",
        package_version="0.0.0",
    )
    active = get_active_runtime_packages(DEV_ACTIVE_PACKAGES)
    assert _contract_targets_active_runtime_packages(parsed, active) is True
    control = parsed.model_copy(update={"compatibility_publish_topics": ()})
    assert _contract_targets_active_runtime_packages(control, active) is False


def test_compatibility_topics_are_exactly_the_inactive_publish_topics() -> None:
    raw = _raw()
    active = get_active_runtime_packages(DEV_ACTIVE_PACKAGES)
    inactive = {
        t
        for t in raw["event_bus"]["publish_topics"]
        if not is_runtime_topic_active(t, active)
    }
    assert inactive
    assert set(raw["compatibility_publish_topics"]) == inactive
