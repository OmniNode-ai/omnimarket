# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The branch deploy command reads its overlay from the settings store at use time (OMN-24052).

Exemplar followed: test_store_resolved_signing_key_omn19998.py (a fake injected into the handler) and
tests/nodes/node_host_table_keys_read_effect (a fake ProtocolOverlayStore holding a record). The overlay file only
bootstraps: it is what the handler reads when the store holds no record of the overlay.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr

from omnimarket.nodes.node_branch_deploy_command_effect import __main__ as entry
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

OVERLAY_ID = "node_branch_deploy_command_effect"


class FakeOverlayStore:
    def __init__(self, record: dict[str, Any] | None) -> None:
        self.record = record
        self.reads: list[str] = []
        self.fail: Exception | None = None

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("the node never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.reads.append(overlay_id)
        if self.fail is not None:
            raise self.fail
        return self.record


class FakeSecrets:
    def __init__(self, held: dict[tuple[str, str], str]) -> None:
        self._held = held
        self.asked: list[tuple[str, str]] = []

    async def read(self, folder: str, name: str) -> SecretStr | None:
        self.asked.append((folder, name))
        value = self._held.get((folder, name))
        return SecretStr(value) if value is not None else None


def _document(**changes: Any) -> dict[str, Any]:
    return {**overlay().model_dump(mode="json", exclude_none=True), **changes}


def _handler(
    store: FakeOverlayStore, secrets: FakeSecrets, bus: FakeBus
) -> HandlerBranchDeployCommand:
    return HandlerBranchDeployCommand(
        event_bus=bus,
        overlay=overlay(),
        environ={},
        settings_store=secrets,
        overlay_store=store,
        key_check_reader=matching_reader(),
    )


async def test_the_signing_key_name_is_the_one_the_store_holds() -> None:
    store = FakeOverlayStore({"document": _document(hmac_secret_key="STORE_NAME")})
    secrets = FakeSecrets({("/shared/env", "STORE_NAME"): SIGNING_KEY})
    bus = FakeBus()
    result = await _handler(store, secrets, bus).handle(request())
    assert result.status == "published"
    assert store.reads == [OVERLAY_ID]
    assert secrets.asked == [("/shared/env", "STORE_NAME")]


async def test_a_value_changed_in_the_store_is_used_by_the_next_command() -> None:
    store = FakeOverlayStore({"document": _document(hmac_secret_key="FIRST_NAME")})
    secrets = FakeSecrets(
        {
            ("/shared/env", "FIRST_NAME"): SIGNING_KEY,
            ("/shared/env", "SECOND_NAME"): SIGNING_KEY,
        }
    )
    handler = _handler(store, secrets, FakeBus())
    await handler.handle(request())
    store.record = {"document": _document(hmac_secret_key="SECOND_NAME")}
    await handler.handle(request())
    assert [name for _folder, name in secrets.asked] == ["FIRST_NAME", "SECOND_NAME"]


async def test_a_store_holding_no_record_leaves_the_overlay_file_in_force() -> None:
    store = FakeOverlayStore(None)
    secrets = FakeSecrets({("/shared/env", SIGNING_ENV): SIGNING_KEY})
    result = await _handler(store, secrets, FakeBus()).handle(request())
    assert result.status == "published"
    assert secrets.asked == [("/shared/env", SIGNING_ENV)]


async def test_a_store_that_does_not_answer_refuses_and_publishes_nothing() -> None:
    store = FakeOverlayStore(None)
    store.fail = ConnectionError("down")
    bus = FakeBus()
    result = await _handler(store, FakeSecrets({}), bus).handle(request())
    assert result.status == "refused"
    assert "settings store" in result.detail
    assert bus.published == []


async def test_a_store_document_the_model_refuses_is_refused_not_merged() -> None:
    store = FakeOverlayStore({"document": {"scope": ""}})
    bus = FakeBus()
    result = await _handler(store, FakeSecrets({}), bus).handle(request())
    assert result.status == "refused"
    assert bus.published == []


def test_the_entry_wires_the_store_its_bootstrap_inputs_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[dict[str, str]] = []
    fake = FakeOverlayStore(None)

    def fake_build(bootstrap: Any, **_kw: Any) -> FakeOverlayStore:
        built.append(dict(bootstrap))
        return fake

    monkeypatch.setattr(entry, "resolve_dialable_broker", lambda *_a, **_k: object())
    monkeypatch.setattr(entry, "_KafkaBus", lambda _broker: FakeBus())
    monkeypatch.setattr(entry, "load_overlay", overlay)
    monkeypatch.setattr(entry, "build_overlay_store", fake_build)
    named = {"ONEX_SETTINGS_STORE_KIND": "valkey"}
    handler = entry.build_handler(environ=named)
    assert handler._overlay_store is fake
    assert built == [named]
    assert entry.build_handler(environ={})._overlay_store is None
