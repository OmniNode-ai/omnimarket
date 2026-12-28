# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26044: the delegation orchestrator is wired under the live dev package allowlist.

From 2026-12-21T05:13Z cloud dev refused every onex.cmd.omnibase-infra.delegation-request.v1
record with "No dispatcher found": omnimarket#8237 added onex.evt.omniintelligence.llm-call-completed.v1
to this contract's publish_topics, omniintelligence is not in ONEX_ACTIVE_RUNTIME_PACKAGES on dev
(omnibase_infra,omnimarket), and discovery skipped the whole contract. This drives the runtime's own
parser and gate, with a control that drops the field.
"""

from __future__ import annotations

import pytest
import yaml
from omnibase_infra.runtime.auto_wiring.discovery import (
    _contract_targets_active_runtime_packages,
    _parse_contract,
)
from omnibase_infra.utils.util_runtime_packages import (
    get_active_runtime_packages,
    is_runtime_topic_active,
)

from omnimarket.nodes.node_delegation_orchestrator.plugin import _CONTRACT_PATH

pytestmark = pytest.mark.unit

DEV_ACTIVE_PACKAGES = "omnibase_infra,omnimarket"


def test_discovery_gate_wires_the_orchestrator_under_the_dev_allowlist() -> None:
    parsed = _parse_contract(
        contract_path=_CONTRACT_PATH,
        entry_point_name="node_delegation_orchestrator",
        package_name="omnimarket",
        package_version="0.0.0",
    )
    active = get_active_runtime_packages(DEV_ACTIVE_PACKAGES)
    assert _contract_targets_active_runtime_packages(parsed, active) is True
    control = parsed.model_copy(update={"compatibility_publish_topics": ()})
    assert _contract_targets_active_runtime_packages(control, active) is False


def test_compatibility_topics_are_exactly_the_inactive_publish_topics() -> None:
    raw = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
    active = get_active_runtime_packages(DEV_ACTIVE_PACKAGES)
    inactive = {
        t
        for t in raw["event_bus"]["publish_topics"]
        if not is_runtime_topic_active(t, active)
    }
    assert inactive
    assert set(raw["compatibility_publish_topics"]) == inactive
