# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21334: the compaction pack build is wired under the dev package allowlist.

Dev runtimes activate omnibase_infra and omnimarket only, and discovery skips a
contract that publishes into another package domain. Both compaction
orchestrators publish omniintelligence topics, so neither handler was registered
and every compaction fell back to native. This drives the runtime's own
discovery over both contracts.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.utils.util_runtime_packages import (
    get_active_runtime_packages,
    is_runtime_topic_active,
)

pytestmark = pytest.mark.unit

_DEV_ACTIVE_PACKAGES = "omnibase_infra,omnimarket"
_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_WIRED_NODES = (
    "node_context_compaction_orchestrator",
    "node_context_pack_orchestrator",
)


@pytest.mark.parametrize("node", _WIRED_NODES)
def test_discovery_registers_the_handlers_under_the_dev_allowlist(
    node: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_ACTIVE_RUNTIME_PACKAGES", _DEV_ACTIVE_PACKAGES)

    manifest = discover_contracts_from_paths([_NODES / node / "contract.yaml"])

    assert manifest.errors == ()
    assert [s.reason for s in manifest.skips] == []
    assert [c.name for c in manifest.contracts] == [node]


@pytest.mark.parametrize("node", _WIRED_NODES)
def test_compatibility_topics_are_exactly_the_inactive_publish_topics(
    node: str,
) -> None:
    raw = yaml.safe_load((_NODES / node / "contract.yaml").read_text(encoding="utf-8"))
    active = get_active_runtime_packages(_DEV_ACTIVE_PACKAGES)
    inactive = {
        topic
        for topic in raw["event_bus"]["publish_topics"]
        if not is_runtime_topic_active(topic, active)
    }

    assert inactive
    assert set(raw.get("compatibility_publish_topics") or ()) == inactive
