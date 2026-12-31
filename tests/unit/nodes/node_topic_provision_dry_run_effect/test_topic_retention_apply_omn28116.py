# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The topic apply raises a topic's declared retention.bytes on a topic that already exists (OMN-28116).

The fake broker answers in the aiokafka response shapes and replaces the whole set of topic
overrides on alter, as the AlterConfigs request does, so a lost override fails here.
"""

from __future__ import annotations

import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from omnimarket.models.topic_provision.enum_topic_provision import (
    EnumTopicProvisionMode,
)
from omnimarket.models.topic_provision.model_topic_provision_overlay import (
    ModelTopicProvisionOverlay,
)
from omnimarket.models.topic_provision.model_topic_provision_rule import (
    ModelTopicProvisionRule,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.adapters.broker_topics import (
    AiokafkaBrokerTopicCreator,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.handlers import (
    handler_writer_topic_apply as apply_module,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.handlers.handler_writer_topic_apply import (
    HandlerWriterTopicApply,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.models.model_topic_provision_dry_run_request import (
    ModelTopicProvisionDryRunRequest,
)

pytestmark = pytest.mark.unit

CAPTURE_TOPIC = "onex.cmd.omniintelligence.content-captured.v1"
ONE_GIB = 1024**3
CAPTURE_BYTES = 16 * ONE_GIB
OTHER_TOPIC = "onex.evt.omnimarket.retention-fixture.v1"
DYNAMIC_TOPIC = 1
STATIC_BROKER = 4
DEFAULT = 5


class FakeBroker:
    """Topics with per-topic overrides; broker defaults answer for everything else."""

    def __init__(
        self,
        topics: dict[str, dict[str, str]],
        *,
        api_version: int = 2,
        refuse_alter: tuple[str, ...] = (),
        refuse_describe: tuple[str, ...] = (),
        sensitive: tuple[str, ...] = (),
    ) -> None:
        self.topics = topics
        self.api_version = api_version
        self.refuse_alter = refuse_alter
        self.refuse_describe = refuse_describe
        self.sensitive = sensitive
        self.altered: list[str] = []
        self.opened = 0
        self.bootstrap_servers = "broker.invalid:9092"
        self.connected_to: list[str] = []

    async def list_topics(self) -> tuple[str, ...]:
        return tuple(sorted(self.topics))

    async def create_topic(self, name: str, partitions: int, replicas: int) -> bool:
        created = name not in self.topics
        self.topics.setdefault(name, {})
        return created

    @asynccontextmanager
    async def open(self, servers: str) -> AsyncIterator[FakeBroker]:
        self.opened += 1
        self.connected_to.append(servers)
        yield self

    async def describe_configs(self, resources: list[Any]) -> list[Any]:
        [resource] = resources
        name = resource.name
        if name in self.refuse_describe:
            return [
                SimpleNamespace(
                    API_VERSION=self.api_version,
                    resources=[(29, "not authorized", 2, name, [])],
                )
            ]
        overrides = self.topics[name]
        defaults = {
            "retention.bytes": (str(ONE_GIB), DEFAULT),
            "retention.ms": ("604800000", DEFAULT),
            "segment.bytes": ("134217728", STATIC_BROKER),
            "cleanup.policy": ("delete", DEFAULT),
        }
        entries = []
        for key in sorted({*defaults, *overrides}):
            value, source = (
                (overrides[key], DYNAMIC_TOPIC) if key in overrides else defaults[key]
            )
            hidden = key in self.sensitive
            entries.append((key, None if hidden else value, False, source, hidden, []))
        return [
            SimpleNamespace(
                API_VERSION=self.api_version, resources=[(0, None, 2, name, entries)]
            )
        ]

    async def alter_configs(self, resources: list[Any]) -> list[Any]:
        [resource] = resources
        name = resource.name
        self.altered.append(name)
        if name in self.refuse_alter:
            return [SimpleNamespace(resources=[(29, "not authorized", 2, name)])]
        self.topics[name] = dict(resource.configs)
        return [SimpleNamespace(resources=[(0, None, 2, name)])]


def _declaring_root(tmp_path: Path, name: str, topic: str, value: str) -> str:
    node = tmp_path / name / "node_fixture"
    node.mkdir(parents=True)
    (node / "contract.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "node_fixture",
                "consumed_events": [
                    {
                        "topic": topic,
                        "topic_config": {"kafka_config": {"retention.bytes": value}},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(tmp_path / name)


async def _apply(broker: FakeBroker, *roots: str) -> Any:
    """One apply pass over an overlay whose own root plans nothing."""
    empty = Path(tempfile.mkdtemp())
    overlay = ModelTopicProvisionOverlay(
        profile="effects", contract_roots=(str(empty), *roots)
    )
    request = ModelTopicProvisionDryRunRequest(
        overlay=overlay,
        rule=ModelTopicProvisionRule(mode=EnumTopicProvisionMode.ALL),
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(apply_module, "admin_client", broker.open, raising=False)
        return await HandlerWriterTopicApply(broker, broker).handle(request)


async def test_the_declared_size_reaches_the_existing_capture_topic() -> None:
    """No overlay root: the declaration comes from this package's own node contracts."""
    broker = FakeBroker({CAPTURE_TOPIC: {}})

    result = await _apply(broker)

    assert broker.topics[CAPTURE_TOPIC]["retention.bytes"] == str(CAPTURE_BYTES)
    [row] = result.retention
    assert (row.topic, row.declared_bytes, row.broker_bytes, row.action) == (
        CAPTURE_TOPIC,
        CAPTURE_BYTES,
        ONE_GIB,
        "raised",
    )


async def test_a_size_already_set_by_hand_is_read_and_not_written() -> None:
    broker = FakeBroker({CAPTURE_TOPIC: {"retention.bytes": str(CAPTURE_BYTES)}})

    result = await _apply(broker)

    assert broker.altered == []
    [row] = result.retention
    assert (row.broker_bytes, row.action) == (CAPTURE_BYTES, "unchanged")


@pytest.mark.parametrize("held", [str(CAPTURE_BYTES + 1), "-1"])
async def test_a_larger_or_unlimited_broker_size_is_never_lowered(held: str) -> None:
    broker = FakeBroker({CAPTURE_TOPIC: {"retention.bytes": held}})

    result = await _apply(broker)

    assert broker.altered == []
    assert [row.action for row in result.retention] == ["kept_larger"]


async def test_the_other_overrides_of_the_topic_survive_the_write() -> None:
    broker = FakeBroker(
        {
            CAPTURE_TOPIC: {
                "retention.bytes": str(4 * ONE_GIB),
                "retention.ms": "172800000",
            }
        }
    )

    result = await _apply(broker)

    [row] = result.retention
    assert (row.broker_bytes, row.action) == (4 * ONE_GIB, "raised")
    assert broker.altered == [CAPTURE_TOPIC]

    # segment.bytes comes from the broker's static settings, not from the topic: it stays unpinned.
    assert broker.topics[CAPTURE_TOPIC] == {
        "retention.bytes": str(CAPTURE_BYTES),
        "retention.ms": "172800000",
    }


async def test_unlimited_is_declared_as_larger_than_any_size(tmp_path: Path) -> None:
    broker = FakeBroker({OTHER_TOPIC: {}})

    await _apply(broker, _declaring_root(tmp_path, "a", OTHER_TOPIC, "-1"))

    assert broker.topics[OTHER_TOPIC] == {"retention.bytes": "-1"}


@pytest.mark.parametrize(
    "values", [("2000000000", "-1"), ("-1", "2000000000")], ids=["last", "first"]
)
async def test_two_roots_that_disagree_keep_the_larger_size(
    tmp_path: Path, values: tuple[str, str]
) -> None:
    broker = FakeBroker({OTHER_TOPIC: {}})
    roots = [
        _declaring_root(tmp_path, name, OTHER_TOPIC, value)
        for name, value in zip(("a", "b"), values, strict=True)
    ]

    await _apply(broker, *roots)

    assert broker.topics[OTHER_TOPIC] == {"retention.bytes": "-1"}


async def test_a_declared_topic_the_broker_lacks_opens_no_connection() -> None:
    broker = FakeBroker({OTHER_TOPIC: {}})

    result = await _apply(broker)

    assert result.retention == ()
    assert broker.opened == 0


@pytest.mark.parametrize(
    ("kwargs", "cause"),
    [
        ({"refuse_describe": (CAPTURE_TOPIC,)}, "describe refused"),
        ({"refuse_alter": (CAPTURE_TOPIC,)}, "alter refused"),
        ({"api_version": 0}, "without config sources"),
    ],
)
async def test_a_write_that_cannot_be_made_safely_raises_and_names_the_topic(
    kwargs: dict[str, Any], cause: str
) -> None:
    broker = FakeBroker({CAPTURE_TOPIC: {}}, **kwargs)

    with pytest.raises(apply_module.TopicRetentionApplyError, match=cause) as raised:
        await _apply(broker)

    assert CAPTURE_TOPIC in str(raised.value)
    assert broker.topics[CAPTURE_TOPIC] == {}


async def test_an_override_whose_value_is_hidden_stops_the_write() -> None:
    broker = FakeBroker(
        {CAPTURE_TOPIC: {"retention.ms": "1"}}, sensitive=("retention.ms",)
    )

    with pytest.raises(apply_module.TopicRetentionApplyError, match="hidden"):
        await _apply(broker)

    assert broker.altered == []


async def test_one_refused_topic_does_not_stop_the_others(tmp_path: Path) -> None:
    broker = FakeBroker(
        {CAPTURE_TOPIC: {}, OTHER_TOPIC: {}}, refuse_alter=(CAPTURE_TOPIC,)
    )

    with pytest.raises(apply_module.TopicRetentionApplyError):
        await _apply(broker, _declaring_root(tmp_path, "a", OTHER_TOPIC, "2000000000"))

    assert broker.topics[OTHER_TOPIC] == {"retention.bytes": "2000000000"}


async def test_a_writer_with_no_broker_address_applies_nothing() -> None:
    class Unaddressed(FakeBroker):
        def __init__(self) -> None:
            super().__init__({CAPTURE_TOPIC: {}})
            del self.bootstrap_servers

    broker = Unaddressed()

    result = await _apply(broker)

    assert result.retention == ()
    assert broker.altered == []


async def test_the_real_creator_names_the_broker_the_apply_connects_to() -> None:
    broker = FakeBroker({CAPTURE_TOPIC: {}})
    request = ModelTopicProvisionDryRunRequest(
        overlay=ModelTopicProvisionOverlay(
            profile="effects", contract_roots=(tempfile.mkdtemp(),)
        ),
        rule=ModelTopicProvisionRule(mode=EnumTopicProvisionMode.ALL),
    )
    creator = AiokafkaBrokerTopicCreator("lane.invalid:9092")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(apply_module, "admin_client", broker.open, raising=False)
        await HandlerWriterTopicApply(broker, creator).handle(request)

    assert broker.connected_to == ["lane.invalid:9092"]
    assert broker.topics[CAPTURE_TOPIC] == {"retention.bytes": str(CAPTURE_BYTES)}
