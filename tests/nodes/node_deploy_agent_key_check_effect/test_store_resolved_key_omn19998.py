# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deploy agent's expected key resolves through the declared secret store when the environment lacks it (OMN-19998).

Exemplar followed: tests/nodes/node_branch_deploy_command_effect/test_store_resolved_signing_key_omn19998.py (a fake
ProtocolSettingStore injected into the handler). Order: the environment first, then the store folder and key the overlay names.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.models.model_deploy_agent_key_check import key_check_value
from omnimarket.nodes.node_deploy_agent_key_check_effect.handlers.handler_deploy_agent_key_check import (
    HandlerDeployAgentKeyCheck,
)
from omnimarket.nodes.node_deploy_agent_key_check_effect.overlay import (
    ModelDeployAgentKeyCheckOverlay,
)
from tests.nodes.node_deploy_agent_key_check_effect.support import (
    AGENT_KEY,
    AGENT_KEY_ENV,
    overlay,
    request,
)

pytestmark = pytest.mark.unit


class FakeStore:
    def __init__(self, held: dict[tuple[str, str], str]) -> None:
        self._held = held
        self.asked: list[tuple[str, str]] = []

    async def read(self, folder: str, name: str) -> SecretStr | None:
        self.asked.append((folder, name))
        value = self._held.get((folder, name))
        return SecretStr(value) if value is not None else None


async def test_key_absent_from_env_resolves_from_store() -> None:
    store = FakeStore({("/shared/env", AGENT_KEY_ENV): AGENT_KEY})
    handler = HandlerDeployAgentKeyCheck(
        overlay=overlay(), environ={}, settings_store=store
    )
    result = await handler.handle(request())
    assert result.status == "served"
    assert result.key_check == key_check_value(AGENT_KEY)
    assert store.asked == [("/shared/env", AGENT_KEY_ENV)]
    assert AGENT_KEY not in result.detail


async def test_env_is_first_source_store_not_asked() -> None:
    store = FakeStore({("/shared/env", AGENT_KEY_ENV): "other-key"})
    handler = HandlerDeployAgentKeyCheck(
        overlay=overlay(), environ={AGENT_KEY_ENV: AGENT_KEY}, settings_store=store
    )
    result = await handler.handle(request())
    assert result.status == "served"
    assert result.key_check == key_check_value(AGENT_KEY)
    assert store.asked == []


async def test_absent_from_env_and_store_is_refused() -> None:
    handler = HandlerDeployAgentKeyCheck(
        overlay=overlay(), environ={}, settings_store=FakeStore({})
    )
    result = await handler.handle(request())
    assert result.status == "refused"
    assert result.key_check == ""


async def test_overlay_names_the_store_folder_and_key() -> None:
    store = FakeStore({("/dev/env", "STORE_HELD_NAME"): AGENT_KEY})
    named = overlay().model_copy(
        update={
            "agent_key_secret_key": "STORE_HELD_NAME",
            "agent_key_secret_folder": "/dev/env",
        }
    )
    handler = HandlerDeployAgentKeyCheck(
        overlay=named, environ={}, settings_store=store
    )
    result = await handler.handle(request())
    assert result.status == "served"
    assert store.asked == [("/dev/env", "STORE_HELD_NAME")]


def test_overlay_refuses_a_relative_store_folder() -> None:
    document = overlay().model_dump() | {"agent_key_secret_folder": "relative"}
    with pytest.raises(ValidationError):
        ModelDeployAgentKeyCheckOverlay.model_validate(document)


async def test_runtime_built_handler_reads_the_store_the_overlay_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runtime builds the handler with no store; a store-naming overlay makes it use the real secret store reader."""
    store = FakeStore({("/dev/env", "STORE_HELD_NAME"): AGENT_KEY})
    monkeypatch.setattr(
        "omnimarket.nodes.node_deploy_agent_key_check_effect.handlers.handler_deploy_agent_key_check.SecretStoreSettingsReader",
        lambda: store,
    )
    named = overlay().model_copy(
        update={
            "agent_key_secret_key": "STORE_HELD_NAME",
            "agent_key_secret_folder": "/dev/env",
        }
    )
    result = await HandlerDeployAgentKeyCheck(overlay=named, environ={}).handle(
        request()
    )
    assert result.status == "served"
    assert result.key_check == key_check_value(AGENT_KEY)
    assert store.asked == [("/dev/env", "STORE_HELD_NAME")]


async def test_runtime_built_handler_asks_no_store_when_overlay_names_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeStore({("/shared/env", AGENT_KEY_ENV): AGENT_KEY})
    monkeypatch.setattr(
        "omnimarket.nodes.node_deploy_agent_key_check_effect.handlers.handler_deploy_agent_key_check.SecretStoreSettingsReader",
        lambda: store,
    )
    result = await HandlerDeployAgentKeyCheck(overlay=overlay(), environ={}).handle(
        request()
    )
    assert result.status == "refused"
    assert store.asked == []
