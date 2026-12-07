# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stability tenant key lands in the store environment stability reads (OMN-26566).

``register-tenant-key --store central`` wrote through the machine overlay, whose
``environment`` is ``dev``; the stability lane reads environment ``stability``,
so a stability tenant key registered from a dev-overlay machine landed where
stability never looked. ``--secret-environment`` names the store environment of
the write; the overlay's environment stays the default.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from omnimarket.cli import cli_secret
from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.nodes.node_secret_store_effect.handlers import handler_secret_store
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)
from omnimarket.nodes.node_secret_store_effect.models import (
    EnumSecretStoreOperation,
    EnumSecretStoreOutcome,
    ModelSecretStoreOverlay,
    ModelSecretStoreRequest,
)
from omnimarket.projection import credential_publisher

pytestmark = pytest.mark.unit
_VALUE = "sk-test-env-secret-never-printed-or-published"
_TENANT = "stability-canary"


class _BootstrapStore:
    async def get_secret(self, key: str) -> str | None:
        return f"value-for-{key}"


class _RecordingStore:
    def __init__(self) -> None:
        self.keys: list[str] = []

    async def get_secret(self, key: str) -> str | None:
        return None

    async def set_secret(self, key: str, value: str) -> bool:
        self.keys.append(key)
        return True

    async def delete_secret(self, key: str) -> bool:
        return False

    async def list_keys(self, prefix: str | None = None) -> list[str]:
        return []

    async def health_check(self) -> bool:
        return True

    async def close(self, timeout_seconds: float = 30.0) -> None:
        return None


def _infisical_overlay() -> ModelSecretStoreOverlay:
    return ModelSecretStoreOverlay(
        provider="infisical",
        address="https://secrets.example.test",
        project_id=UUID("00000000-0000-0000-0000-000000000001"),
        environment="dev",
        client_id_ref="id-ref",
        client_secret_ref="secret-ref",
    )


def _capture_overlay_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_RecordingStore, list[str | None]]:
    seen: list[str | None] = []
    store = _RecordingStore()

    def fake_store_for(overlay: ModelSecretStoreOverlay, **_kwargs: Any) -> Any:
        seen.append(overlay.environment)
        return store

    monkeypatch.setattr(handler_secret_store, "secret_store_for", fake_store_for)
    return store, seen


async def _create(handler: HandlerSecretStore) -> EnumSecretStoreOutcome:
    result = await handler.handle(
        ModelSecretStoreRequest(
            operation=EnumSecretStoreOperation.CREATE,
            reference="secret://onex/tenant-credentials/cred_x",
            value=SecretStr(_VALUE),
        )
    )
    return result.outcome


@pytest.mark.asyncio
async def test_handler_environment_overrides_the_overlay_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, seen = _capture_overlay_environment(monkeypatch)
    handler = HandlerSecretStore(
        overlay=_infisical_overlay(),
        bootstrap_store=_BootstrapStore(),
        environment="stability",
    )
    assert await _create(handler) is EnumSecretStoreOutcome.CREATED
    assert seen == ["stability"]
    assert len(store.keys) == 1


@pytest.mark.asyncio
async def test_handler_without_environment_keeps_the_overlay_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store, seen = _capture_overlay_environment(monkeypatch)
    handler = HandlerSecretStore(
        overlay=_infisical_overlay(), bootstrap_store=_BootstrapStore()
    )
    assert await _create(handler) is EnumSecretStoreOutcome.CREATED
    assert seen == ["dev"]


def _wire_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> tuple[list[str | None], LocalByokCredentialStore]:
    asked: list[str | None] = []
    remote = _RecordingStore()

    def handler_for(environment: str | None = None) -> HandlerSecretStore:
        asked.append(environment)
        return HandlerSecretStore(
            store=remote, overlay=_infisical_overlay(), environment=environment
        )

    local = LocalByokCredentialStore(db_path=tmp_path / "delegation.sqlite")

    class FakeBus:
        async def start(self) -> None: ...
        async def close(self) -> None: ...
        async def publish_envelope(
            self, envelope: Any, topic: str, *, key: bytes | None = None
        ) -> None: ...

    monkeypatch.setattr(cli_secret, "_central_secret_handler", handler_for)
    monkeypatch.setattr(cli_secret, "_tenant_key_store", lambda: local)
    monkeypatch.setattr(cli_secret, "_tenant_key_event_bus", lambda: FakeBus())
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: False)
    monkeypatch.setattr(
        credential_publisher, "mint_api_key_ref", lambda *_a: "cred_fixed"
    )
    for name in ("ONEX_LAB_RUN_HOSTS", "ONEX_LANE_HOST", "ONEX_REMOTE_LANE_HOST"):
        monkeypatch.delenv(name, raising=False)
    return asked, local


def _register(*extra: str) -> Any:
    return CliRunner().invoke(
        cli_secret.secret_group,
        [
            "register-tenant-key",
            "glm",
            "--tenant",
            _TENANT,
            "--plan",
            "general_api",
            "--expires",
            "2099-01-01",
            "--model",
            "glm-5",
            *extra,
        ],
        input=f"{_VALUE}\n",
    )


def test_register_central_names_the_stability_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    asked, _local = _wire_cli(monkeypatch, tmp_path)
    result = _register("--store", "central", "--secret-environment", "stability")
    assert result.exit_code == 0, result.output
    assert asked == ["stability"]
    assert _VALUE not in result.output
    assert json.loads(result.output)["api_key_ref"] == "cred_fixed"


def test_register_central_without_the_option_uses_the_overlay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    asked, _local = _wire_cli(monkeypatch, tmp_path)
    result = _register("--store", "central")
    assert result.exit_code == 0, result.output
    assert asked == [None]


def test_secret_environment_is_refused_for_the_local_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    asked, local = _wire_cli(monkeypatch, tmp_path)
    result = _register("--secret-environment", "stability")
    assert result.exit_code != 0
    assert "--store central" in result.output
    assert "nothing was stored" in result.output.lower()
    assert asked == []
    assert not local.db_path.exists()


def test_revoke_central_names_the_stability_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    asked, _local = _wire_cli(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        cli_secret.secret_group,
        [
            "revoke-tenant-key",
            "cred_fixed",
            "--tenant",
            _TENANT,
            "--store",
            "central",
            "--secret-environment",
            "stability",
        ],
    )
    assert asked == ["stability"], result.output
