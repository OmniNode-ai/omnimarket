# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bootstrap admin login is read from the secret store, never from a host file (OMN-27397).

A cluster Keycloak takes its bootstrap admin password from the secret store (the apply that
deploys it files the password there, create-only, and renders the pod's secret from it), so the
node reads the same store reference by folder and key. The overlay names the admin user and the
reference, never a value.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dev_keycloak_client_effect.handlers import (
    HandlerDevKeycloakClient,
    ModelDevKeycloakClientCommand,
)
from omnimarket.nodes.node_dev_keycloak_client_effect.overlay import (
    ModelDevKeycloakClientOverlay,
)

from .fakes import FakeKeycloak, FakeKeyGenerator, FakeSettingStore

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_dev_keycloak_client_effect"
)
_ADMIN_VALUE = "admin-value-held-by-the-store"
_CLIENT_VALUE = "client-value-held-by-the-store"


def _document() -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(
        (_NODE / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    return document


def _overlay() -> ModelDevKeycloakClientOverlay:
    return ModelDevKeycloakClientOverlay.model_validate(_document())


def _rig(
    *, stored: bool = True
) -> tuple[HandlerDevKeycloakClient, FakeKeycloak, FakeSettingStore, FakeKeyGenerator]:
    overlay = _overlay()
    bootstrap = overlay.bootstrap
    transport = FakeKeycloak(
        base_url=overlay.keycloak.base_url,
        admin_username=bootstrap.username,
        admin_password=_ADMIN_VALUE,
    )
    store = FakeSettingStore()
    store.set(overlay.client.secret_folder, overlay.client.secret_key, _CLIENT_VALUE)
    if stored:
        store.set(bootstrap.secret_folder, bootstrap.secret_key, _ADMIN_VALUE)
    generator = FakeKeyGenerator(outcome="exists")
    handler = HandlerDevKeycloakClient(
        overlay=overlay,
        transport=transport,
        settings_store=store,
        key_generator=generator,
        contract_path=_NODE / "contract.yaml",
    )
    return handler, transport, store, generator


def test_run_signs_in_with_the_password_the_store_holds() -> None:
    handler, transport, _store, generator = _rig()
    result = asyncio.run(
        handler.handle(ModelDevKeycloakClientCommand(lane="dev", write=True))
    )

    assert result.outcome.value == "ensured", result.detail
    assert transport.token_forms[0]["username"] == _overlay().bootstrap.username
    assert transport.token_forms[0]["password"] == _ADMIN_VALUE
    # the admin login is not this node's to generate: only the client secret is
    assert generator.calls == ["dev_keycloak_client_secret"]
    assert _ADMIN_VALUE not in result.model_dump_json()


def test_probe_reads_the_store_and_generates_nothing() -> None:
    handler, transport, store, generator = _rig()
    result = asyncio.run(
        handler.handle(ModelDevKeycloakClientCommand(lane="dev", write=False))
    )

    bootstrap = _overlay().bootstrap
    assert result.outcome.value == "ready"
    assert store.calls == [(bootstrap.secret_folder, bootstrap.secret_key)]
    assert generator.calls == []
    assert transport.call_log == []


def test_a_login_the_store_does_not_hold_names_the_reference() -> None:
    handler, transport, _store, _generator = _rig(stored=False)
    result = asyncio.run(
        handler.handle(ModelDevKeycloakClientCommand(lane="dev", write=True))
    )

    bootstrap = _overlay().bootstrap
    assert result.outcome.value == "bootstrap_credential_missing"
    assert result.expected_location == (
        f"{bootstrap.secret_folder}/{bootstrap.secret_key}"
    )
    assert transport.call_log == []


# --- while the deployed document moves (OMN-27397): it still holds the old host env file bootstrap block --------------

_RETIRED_LOGIN = {
    "env_file": ".example/.env",
    "username_name": "ADMIN_USERNAME",
    "password_name": "ADMIN_PASSWORD",
    "admin_client_id": "admin-cli",
}


def test_the_old_document_loads_and_a_run_on_it_reads_and_calls_nothing() -> None:
    document = _document()
    document["bootstrap"] = dict(_RETIRED_LOGIN)
    transport = FakeKeycloak()
    store = FakeSettingStore()
    generator = FakeKeyGenerator(outcome="exists")
    handler = HandlerDevKeycloakClient(
        overlay=ModelDevKeycloakClientOverlay.model_validate(document),
        transport=transport,
        settings_store=store,
        key_generator=generator,
        contract_path=_NODE / "contract.yaml",
    )

    result = asyncio.run(
        handler.handle(ModelDevKeycloakClientCommand(lane="dev", write=True))
    )

    assert result.outcome.value == "bootstrap_credential_missing"
    assert store.calls == []
    assert generator.calls == []
    assert transport.call_log == []


@pytest.mark.parametrize(
    "bootstrap",
    [
        {"admin_client_id": "admin-cli"},
        {"admin_client_id": "admin-cli", "username": "admin"},
        {**_RETIRED_LOGIN, "username": "admin"},
        {key: value for key, value in _RETIRED_LOGIN.items() if key != "env_file"},
    ],
)
def test_a_bootstrap_block_that_is_neither_whole_shape_is_refused(
    bootstrap: dict[str, str],
) -> None:
    document = _document()
    document["bootstrap"] = bootstrap
    with pytest.raises(ValueError, match="secret_folder"):
        ModelDevKeycloakClientOverlay.model_validate(document)
