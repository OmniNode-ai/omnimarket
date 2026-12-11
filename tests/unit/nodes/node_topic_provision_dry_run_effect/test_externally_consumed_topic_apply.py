# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The apply creates a publish topic a contract declares as externally consumed, and only those."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.models.topic_provision.enum_topic_provision import (
    EnumTopicProvisionMode,
)
from omnimarket.models.topic_provision.model_topic_provision_overlay import (
    ModelTopicProvisionOverlay,
)
from omnimarket.models.topic_provision.model_topic_provision_rule import (
    ModelTopicProvisionRule,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.handlers.handler_writer_topic_apply import (
    HandlerWriterTopicApply,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.models.model_topic_provision_dry_run_request import (
    ModelTopicProvisionDryRunRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
REVOKE_COMPLETED = "onex.evt.omnimarket.tenant-api-key-revoke-completed.v1"
EXTERNAL_TOPIC = "onex.evt.omnimarket.example-external-result.v1"
INTERNAL_TOPIC = "onex.evt.omnimarket.example-internal-result.v1"
UNPUBLISHED_TOPIC = "onex.evt.omnimarket.example-foreign-result.v1"

CONTRACT = f"""\
name: node_example_external
contract_name: node_example_external
runtime_profiles: [effects]
event_bus:
  subscribe_topics: []
  publish_topics:
    - {EXTERNAL_TOPIC}
    - {INTERNAL_TOPIC}
externally_consumed_topics:
  - {EXTERNAL_TOPIC}
  - {UNPUBLISHED_TOPIC}
"""


class FakeBroker:
    def __init__(self) -> None:
        self.live: list[str] = []

    async def list_topics(self) -> tuple[str, ...]:
        return tuple(sorted(self.live))

    async def create_topic(self, name: str, partitions: int, replicas: int) -> bool:
        if name in self.live:
            return False
        self.live.append(name)
        return True


def _request(root: Path) -> ModelTopicProvisionDryRunRequest:
    return ModelTopicProvisionDryRunRequest(
        overlay=ModelTopicProvisionOverlay(
            profile="effects", contract_roots=(str(root),)
        ),
        rule=ModelTopicProvisionRule(mode=EnumTopicProvisionMode.ALL),
    )


async def test_apply_creates_only_the_published_externally_consumed_topic(
    tmp_path: Path,
) -> None:
    node = tmp_path / "node_example_external"
    node.mkdir()
    (node / "contract.yaml").write_text(CONTRACT, encoding="utf-8")
    broker = FakeBroker()

    result = await HandlerWriterTopicApply(broker, broker).handle(_request(tmp_path))

    assert result.created == (EXTERNAL_TOPIC,)
    assert INTERNAL_TOPIC not in broker.live
    assert UNPUBLISHED_TOPIC not in broker.live


async def test_apply_creates_the_tenant_api_key_revoke_completed_topic() -> None:
    broker = FakeBroker()
    root = REPO_ROOT / "src/omnimarket/nodes/node_tenant_api_key_effect"

    result = await HandlerWriterTopicApply(broker, broker).handle(_request(root))

    assert REVOKE_COMPLETED in result.created
    assert REVOKE_COMPLETED in broker.live
