# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Failure-first: the cost of checking senders does not grow with the number of messages, nor log in per store read.

A read checked every message on its own, and every store read built a new store client that logged in again, so a
reader with a few dozen waiting messages spent several seconds checking who sent them.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import SecretStr

from omnimarket.enums.enum_agent_message_operation import EnumAgentMessageOperation
from omnimarket.handlers.agent_message.signature import sign_message
from omnimarket.handlers.delegation_scenario_settings import SecretStoreSettingsReader
from omnimarket.models.agent_message.model_agent_message import ModelAgentMessage
from omnimarket.models.agent_message.model_agent_message_request import (
    ModelAgentMessageRequest,
)
from omnimarket.models.agent_message.model_registered_agent_sender import (
    ModelRegisteredAgentSender,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
)
from omnimarket.nodes.node_agent_message_effect.container import (
    container_agent_message_effect as container,
)
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    HandlerAgentMessage,
)
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
    TestAgent,
    make_agent,
)
from tests.unit.nodes.node_agent_message_effect.conftest import FakeBus, message_fields
from tests.unit.nodes.node_secret_store_effect.fake_infisical import (
    CLIENT_ID,
    CLIENT_SECRET,
    PROJECT,
    FakeState,
    running_fake_store,
)

pytestmark = pytest.mark.unit

MESSAGES = 24
IDENTITY_NAMES = ("reader-first-name", "reader-second-name")
LOGIN_PATH_PREFIX = "/api/v3/secrets/raw/"


@dataclass
class CountingDirectory(FakeAgentDirectory):
    """The fake directory, counting what a read asks of it."""

    lookups: list[str] = field(default_factory=list)
    legacy_reads: int = 0

    async def lookup(self, name: str) -> ModelRegisteredAgentSender | None:
        self.lookups.append(name)
        return await super().lookup(name)

    async def accepts_legacy(self) -> bool:
        self.legacy_reads += 1
        return await super().accepts_legacy()


def _publish(bus: FakeBus, agent: TestAgent, index: int) -> None:
    fields = message_fields(
        **{
            "from": agent.name,
            "message_id": f"{agent.name}-{index}",
            "message_schema_version": 1,
        }
    )
    message = ModelAgentMessage.model_validate(fields)
    signed = message.model_copy(
        update={"sender_proof": sign_message(message, agent.signing_key())}
    )
    bus.publish(
        "onex.evt.omnimarket.agent-message.v1",
        signed.model_dump(mode="json", by_alias=True, exclude_none=True),
        key=None,
        correlation_id=None,
    )


def _read_request() -> ModelAgentMessageRequest:
    return ModelAgentMessageRequest(
        operation=EnumAgentMessageOperation.READ,
        to=message_fields()["to"],
        limit=100,
    )


async def test_a_read_asks_once_per_sender_however_many_messages_wait() -> None:
    agents = (
        make_agent("lane-a", "User:test-a"),
        make_agent("lane-b", "User:test-b"),
    )
    directory = CountingDirectory(registered={a.name: a.registered() for a in agents})
    bus = FakeBus()
    for index in range(MESSAGES):
        _publish(bus, agents[index % 2], index)
    bus.publish(
        "onex.evt.omnimarket.agent-message.v1",
        message_fields(**{"from": "lane-a", "message_id": "unsigned-1"}),
        key=None,
        correlation_id=None,
    )
    bus.publish(
        "onex.evt.omnimarket.agent-message.v1",
        message_fields(**{"from": "lane-b", "message_id": "unsigned-2"}),
        key=None,
        correlation_id=None,
    )
    handler = HandlerAgentMessage(bus=bus, registry=directory)

    result = await handler.handle(_read_request())

    assert result.accepted
    assert result.unverified == 2
    assert sorted(directory.lookups) == ["lane-a", "lane-b"]
    assert directory.legacy_reads == 1


async def test_a_sender_revoked_between_two_reads_is_refused_by_the_second() -> None:
    agent = make_agent("lane-a", "User:test-a")
    directory = CountingDirectory(registered={agent.name: agent.registered()})
    bus = FakeBus()
    _publish(bus, agent, 0)
    handler = HandlerAgentMessage(bus=bus, registry=directory)

    first = await handler.handle(_read_request())
    del directory.registered[agent.name]
    second = await handler.handle(_read_request())

    assert len(first.messages) == 1
    assert second.messages == ()
    assert [r.sender for r in second.rejections] == ["lane-a"]


@pytest.fixture
def fake_store() -> Iterator[tuple[str, FakeState]]:
    with running_fake_store() as served:
        yield served


def _reader(tmp_path: Path, address: str) -> SecretStoreSettingsReader:
    first, second = IDENTITY_NAMES
    creds = tmp_path / "credentials.json"
    creds.write_text(json.dumps({first: CLIENT_ID, second: CLIENT_SECRET}))
    creds.chmod(0o600)
    overlay = ModelSecretStoreOverlay.model_validate(
        dict(
            zip(("client_id_ref", "client_secret_ref"), IDENTITY_NAMES, strict=True),
            provider="infisical",
            address=address,
            project_id=PROJECT,
            environment="dev",
        )
    )
    return SecretStoreSettingsReader(
        overlay=overlay, onex_home=tmp_path, reuse_login=True
    )


async def test_one_reader_logs_in_once_for_many_store_reads(
    tmp_path: Path, fake_store: tuple[str, FakeState]
) -> None:
    address, state = fake_store
    state.secrets[("/lab", "ONE")] = "first"
    reader = _reader(tmp_path, address)

    values: list[SecretStr | None] = [
        await reader.read("/lab", name) for name in ("ONE", "ABSENT", "ONE", "ABSENT")
    ]

    assert [v.get_secret_value() if v else None for v in values] == [
        "first",
        None,
        "first",
        None,
    ]
    assert state.logins == 1


async def test_a_failed_store_read_is_not_followed_by_the_held_login(
    tmp_path: Path, fake_store: tuple[str, FakeState]
) -> None:
    address, state = fake_store
    state.secrets[("/lab", "ONE")] = "first"
    reader = _reader(tmp_path, address)
    assert await reader.read("/lab", "ONE") is not None

    state.forced[("GET", f"{LOGIN_PATH_PREFIX}ONE")] = 500
    assert await reader.read("/lab", "ONE") is None
    state.forced.clear()

    assert await reader.read("/lab", "ONE") is not None
    assert state.logins == 2


def test_the_sender_directory_asks_its_store_reader_to_keep_the_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[dict[str, object]] = []

    class Recorder:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs)

    monkeypatch.setattr(
        "omnimarket.handlers.delegation_scenario_settings.SecretStoreSettingsReader",
        Recorder,
    )

    container.create_directory()

    assert built == [{"reuse_login": True}]
