# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's Valkey logins are applied by a node through its contract (config control plane Task 21)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_settings_store_acl_apply_effect.handlers.handler_settings_store_acl_apply import (
    HandlerSettingsStoreAclApply,
    SettingsStoreAclInputMissingError,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.models.model_settings_store_acl_apply_request import (
    ModelSettingsStoreAclApplyRequest,
)

NODE = Path("src/omnimarket/nodes/node_settings_store_acl_apply_effect")
BOOTSTRAP = {
    "ONEX_SETTINGS_STORE_ADDRESS": "store.invalid",
    "ONEX_SETTINGS_STORE_PORT": "7001",
    "ONEX_SETTINGS_STORE_DATABASE": "2",
    "ONEX_SETTINGS_STORE_KEY_PREFIX": "px",
    "ONEX_SETTINGS_STORE_ADMIN_LOGIN": "admin-login",
    "ONEX_SETTINGS_STORE_WRITER_LOGIN": "w-login",
    "ONEX_SETTINGS_STORE_READER_LOGIN": "r-login",
    "ONEX_SETTINGS_STORE_CACHE_LOGIN": "c-login",
    "ONEX_SETTINGS_STORE_CACHE_KEY_PATTERN": "cx:*",
}


class FakeClient:
    def __init__(self) -> None:
        self.commands: list[tuple[str, ...]] = []

    async def execute_command(self, *args: str) -> object:
        self.commands.append(args)
        return b"OK"


class FakeSecrets:
    """Admin password readable; each created password stored create-only, returned once, by name."""

    def __init__(self) -> None:
        self.created: list[str] = []

    def read(self, names: tuple[str, ...]) -> Mapping[str, str]:
        return dict.fromkeys(names, "admin-pw")

    def create(self, name: str) -> str:
        self.created.append(name)
        return f"pw-{name}"


def _handler(
    client: FakeClient, secrets: FakeSecrets, seen: list[dict[str, Any]]
) -> HandlerSettingsStoreAclApply:
    def factory(**kwargs: Any) -> FakeClient:
        seen.append(kwargs)
        return client

    return HandlerSettingsStoreAclApply(client_factory=factory, secrets=secrets)


@pytest.mark.asyncio
async def test_acl_apply_applies_three_logins_with_new_credentials_and_connects_from_bootstrap() -> (
    None
):
    client, secrets, seen = FakeClient(), FakeSecrets(), []
    result = await _handler(client, secrets, seen).handle(
        ModelSettingsStoreAclApplyRequest(bootstrap=BOOTSTRAP)
    )
    assert seen == [
        {
            "host": "store.invalid",
            "port": 7001,
            "database": 2,
            "username": "admin-login",
            "password": "admin-pw",
        }
    ]
    assert sorted(c[2] for c in client.commands) == ["c-login", "r-login", "w-login"]
    assert all(c[:2] == ("ACL", "SETUSER") for c in client.commands)
    assert len(secrets.created) == 3
    assert result.applied == ("c-login", "r-login", "w-login")


@pytest.mark.asyncio
async def test_acl_apply_result_never_carries_a_password() -> None:
    result = await _handler(FakeClient(), FakeSecrets(), []).handle(
        ModelSettingsStoreAclApplyRequest(bootstrap=BOOTSTRAP)
    )
    assert "pw-" not in result.model_dump_json()
    assert "admin-pw" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_acl_apply_dry_run_connects_to_nothing_and_creates_nothing() -> None:
    client, secrets, seen = FakeClient(), FakeSecrets(), []
    result = await _handler(client, secrets, seen).handle(
        ModelSettingsStoreAclApplyRequest(bootstrap=BOOTSTRAP, dry_run=True)
    )
    assert not seen
    assert not client.commands
    assert not secrets.created
    assert result.applied == ()
    assert result.would_apply == (
        "c-login",
        "r-login",
        "w-login",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", sorted(BOOTSTRAP))
async def test_acl_apply_refuses_naming_the_missing_input_before_anything_runs(
    missing: str,
) -> None:
    client, secrets, seen = FakeClient(), FakeSecrets(), []
    bootstrap = {k: v for k, v in BOOTSTRAP.items() if k != missing}
    with pytest.raises(SettingsStoreAclInputMissingError, match=missing):
        await _handler(client, secrets, seen).handle(
            ModelSettingsStoreAclApplyRequest(bootstrap=bootstrap)
        )
    assert not seen
    assert not client.commands
    assert not secrets.created


def test_acl_apply_contract_declares_the_inputs_and_secrets_the_handler_uses() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    block = contract["acl_apply"]
    assert sorted(block["bootstrap_inputs"]) == sorted(BOOTSTRAP)
    assert contract["handler"]["class"] == "HandlerSettingsStoreAclApply"


def test_acl_apply_names_no_address_and_no_default_in_its_source() -> None:
    text = " ".join(p.read_text(encoding="utf-8") for p in NODE.rglob("*.py")) + (
        NODE / "contract.yaml"
    ).read_text(encoding="utf-8")
    for needle in ("localhost", "127.0.0.1", "16379", "6379"):
        assert needle not in text
