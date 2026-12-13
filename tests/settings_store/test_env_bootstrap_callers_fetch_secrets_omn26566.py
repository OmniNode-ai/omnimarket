# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every caller that builds the settings store from the process's bootstrap inputs gives it the store's secret (OMN-26566).

A runtime that declares a store kind with a secret (``store_valkey`` needs ``ONEX_SETTINGS_STORE_PASSWORD``) carries
that secret in its environment, resolved from the secret store at deploy. A caller that builds the store with no secret
fetcher refuses with StoreWiringRefusedError, and the gateway command door builds it while the runtime mounts it, so the
whole runtime fails to boot. Each caller here must build the store with the secret its environment carries.

Exemplar followed: tests/settings_store/test_store_wiring.py (the recording backend double).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers import alarm_post_policy_source
from omnimarket.handlers.overlay_store import store_wiring
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store.model_store_backend import ModelStoreBackendSpec
from omnimarket.nodes.node_gateway_command_door_effect import (
    overlay as command_door_overlay,
)
from omnimarket.nodes.node_host_table_keys_ingest_effect.handlers.handler_overlay_snapshot_write import (
    HandlerOverlaySnapshotWrite,
)
from omnimarket.nodes.node_ticket_hand_edit_alarm_effect import (
    overlay as hand_edit_overlay,
)

pytestmark = pytest.mark.unit

KIND = "net_kind_omn26566"
SECRET_NAME = "NET_PASSWORD_OMN26566"
ENV: dict[str, str] = {
    store_wiring.KIND_INPUT: KIND,
    "NET_ADDRESS_OMN26566": "store.invalid",
    SECRET_NAME: "from-the-deploy-environment",
}


class _RecordingBackend:
    def __init__(self) -> None:
        self.spec = ModelStoreBackendSpec(
            kind=KIND,
            inputs=("NET_ADDRESS_OMN26566",),
            secrets=(SECRET_NAME,),
        )
        self.built: list[Mapping[str, str]] = []

    def build(
        self, inputs: Mapping[str, str], secrets: Mapping[str, str]
    ) -> ProtocolOverlayStore:
        self.built.append(dict(secrets))
        return InMemoryOverlayStore()


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> _RecordingBackend:
    recording = _RecordingBackend()
    monkeypatch.setattr(
        store_wiring, "load_registered_backends", lambda: {KIND: recording}
    )
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    return recording


def _secret_given(backend: _RecordingBackend) -> None:
    assert backend.built == [{SECRET_NAME: ENV[SECRET_NAME]}]


def test_command_door_builds_the_store_with_the_environment_secret(
    backend: _RecordingBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def _capture(*args: object, **kwargs: Any) -> object:
        seen["store"] = kwargs.get("store")
        return command_door_overlay.closed_overlay()

    monkeypatch.setattr(command_door_overlay, "load_structured_overlay", _capture)
    command_door_overlay.load_overlay(dict(ENV))
    _secret_given(backend)
    assert isinstance(seen["store"], InMemoryOverlayStore)


def test_alarm_post_policy_builds_the_store_with_the_environment_secret(
    backend: _RecordingBackend,
) -> None:
    assert isinstance(alarm_post_policy_source._env_store(), InMemoryOverlayStore)
    _secret_given(backend)


def test_ticket_hand_edit_alarm_builds_the_store_with_the_environment_secret(
    backend: _RecordingBackend,
) -> None:
    assert isinstance(hand_edit_overlay.env_store(dict(ENV)), InMemoryOverlayStore)
    _secret_given(backend)


def test_overlay_snapshot_write_builds_the_store_with_the_environment_secret(
    backend: _RecordingBackend,
) -> None:
    assert isinstance(HandlerOverlaySnapshotWrite()._resolve(), InMemoryOverlayStore)
    _secret_given(backend)


def test_a_missing_secret_still_refuses_by_name(
    backend: _RecordingBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SECRET_NAME)
    environ = {k: v for k, v in ENV.items() if k != SECRET_NAME}
    with pytest.raises(
        store_wiring.StoreWiringRefusedError, match=f"no value for {SECRET_NAME}"
    ):
        hand_edit_overlay.env_store(environ)
    assert backend.built == []
