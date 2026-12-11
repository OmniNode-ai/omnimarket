# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The signing key resolves through the declared secret store when the environment lacks it (OMN-19998).

Exemplar followed: tests/nodes/node_dev_signed_in_read_effect (a fake ProtocolSettingStore injected into the handler).
Order: the environment first (existing callers keep working), then the store folder the overlay names.
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from pydantic import SecretStr

from omnimarket.nodes.node_branch_deploy_command_effect.__main__ import build_handler
from omnimarket.nodes.node_branch_deploy_command_effect.handlers.handler_branch_deploy_command import (
    HandlerBranchDeployCommand,
)
from tests.nodes.node_branch_deploy_command_effect.support import (
    SIGNING_ENV,
    SIGNING_KEY,
    FakeBus,
    matching_reader,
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
    store = FakeStore({("/shared/env", SIGNING_ENV): SIGNING_KEY})
    bus = FakeBus()
    handler = HandlerBranchDeployCommand(
        event_bus=bus,
        overlay=overlay(),
        environ={},
        settings_store=store,
        key_check_reader=matching_reader(),
    )
    result = await handler.handle(request())

    assert result.status == "published"
    assert store.asked == [("/shared/env", SIGNING_ENV)]
    body = json.loads(bus.published[0][2])
    sig = body.pop("_signature")
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    assert sig == hmac.new(SIGNING_KEY.encode(), raw, hashlib.sha256).hexdigest()
    assert SIGNING_KEY not in result.detail


async def test_env_is_first_source_store_not_asked() -> None:
    store = FakeStore({("/shared/env", SIGNING_ENV): "other-key"})
    handler = HandlerBranchDeployCommand(
        event_bus=FakeBus(),
        overlay=overlay(),
        environ={SIGNING_ENV: SIGNING_KEY},
        settings_store=store,
        key_check_reader=matching_reader(),
    )
    result = await handler.handle(request())
    assert result.status == "published"
    assert store.asked == []


async def test_absent_from_env_and_store_is_refused() -> None:
    bus = FakeBus()
    handler = HandlerBranchDeployCommand(
        event_bus=bus, overlay=overlay(), environ={}, settings_store=FakeStore({})
    )
    result = await handler.handle(request())
    assert result.status == "refused"
    assert bus.published == []


async def test_entry_assembly_injects_the_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_branch_deploy_command_effect import __main__ as entry

    monkeypatch.setattr(entry, "resolve_dialable_broker", lambda *_a, **_k: object())
    monkeypatch.setattr(entry, "_KafkaBus", lambda _broker: FakeBus())
    monkeypatch.setattr(entry, "load_overlay", overlay)
    handler = build_handler(environ={})
    assert handler._settings_store is not None


async def test_overlay_names_the_store_key_when_it_differs_from_the_env_name() -> None:
    store = FakeStore({("/shared/env", "STORE_HELD_NAME"): SIGNING_KEY})
    held = overlay().model_copy(update={"hmac_secret_key": "STORE_HELD_NAME"})
    handler = HandlerBranchDeployCommand(
        event_bus=FakeBus(),
        overlay=held,
        environ={},
        settings_store=store,
        key_check_reader=matching_reader(),
    )
    result = await handler.handle(request())
    assert result.status == "published"
    assert store.asked == [("/shared/env", "STORE_HELD_NAME")]
