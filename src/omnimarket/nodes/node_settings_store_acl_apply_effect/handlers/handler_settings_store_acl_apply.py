# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EFFECT: apply the settings store's three Valkey logins (writer, reader, cache) from the host's bootstrap inputs.

Every connection value (address, port, database, admin login) and every login name arrives in the request's bootstrap
inputs, which the contract declares; nothing is written here. The admin password is fetched by name from the secret
store; each of the three logins gets a NEW password, created in the secret store (create-only, the value returned once
for this apply and never held, logged or returned in the result) before its access-list command runs. A missing input
refuses with its name before any secret is read or connection opened. A dry run renders and names the logins only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from omnimarket.handlers.overlay_store.valkey_acl import (
    ModelValkeyStoreLogins,
    render_store_acl_commands,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.models.model_settings_store_acl_apply_request import (
    ModelSettingsStoreAclApplyRequest,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.models.model_settings_store_acl_apply_result import (
    ModelSettingsStoreAclApplyResult,
)

ADDRESS = "ONEX_SETTINGS_STORE_ADDRESS"
PORT = "ONEX_SETTINGS_STORE_PORT"
DATABASE = "ONEX_SETTINGS_STORE_DATABASE"
KEY_PREFIX = "ONEX_SETTINGS_STORE_KEY_PREFIX"
ADMIN_LOGIN = "ONEX_SETTINGS_STORE_ADMIN_LOGIN"
WRITER_LOGIN = "ONEX_SETTINGS_STORE_WRITER_LOGIN"
READER_LOGIN = "ONEX_SETTINGS_STORE_READER_LOGIN"
CACHE_LOGIN = "ONEX_SETTINGS_STORE_CACHE_LOGIN"
CACHE_KEY_PATTERN = "ONEX_SETTINGS_STORE_CACHE_KEY_PATTERN"
BOOTSTRAP_INPUTS = (
    ADDRESS, PORT, DATABASE, KEY_PREFIX, ADMIN_LOGIN, WRITER_LOGIN, READER_LOGIN, CACHE_LOGIN, CACHE_KEY_PATTERN,
)  # fmt: skip
ADMIN_PASSWORD_SECRET = "SETTINGS_STORE_ADMIN_PASSWORD"  # secret name, not a value
PASSWORD_SECRET_TEMPLATE = "SETTINGS_STORE_{role}_PASSWORD"  # secret name, not a value


class SettingsStoreAclInputMissingError(ValueError):
    """A bootstrap input the apply needs is missing; the message is its name."""


class ProtocolAclSecrets(Protocol):
    def read(self, names: tuple[str, ...]) -> Mapping[str, str]: ...

    def create(self, name: str) -> str: ...


class ProtocolAclClient(Protocol):
    async def execute_command(self, *args: str) -> object: ...


class HandlerSettingsStoreAclApply:
    def __init__(
        self, *, client_factory: Callable[..., Any], secrets: ProtocolAclSecrets
    ) -> None:
        self._client_factory = client_factory
        self._secrets = secrets

    async def handle(
        self, request: ModelSettingsStoreAclApplyRequest
    ) -> ModelSettingsStoreAclApplyResult:
        inputs = {}
        for name in BOOTSTRAP_INPUTS:
            value = request.bootstrap.get(name, "").strip()
            if not value:
                raise SettingsStoreAclInputMissingError(
                    f"the bootstrap input {name} is missing"
                )
            inputs[name] = value
        logins = ModelValkeyStoreLogins(
            key_prefix=inputs[KEY_PREFIX],
            writer_login=inputs[WRITER_LOGIN],
            reader_login=inputs[READER_LOGIN],
            cache_login=inputs[CACHE_LOGIN],
            cache_key_pattern=inputs[CACHE_KEY_PATTERN],
        )
        names = tuple(
            sorted((logins.writer_login, logins.reader_login, logins.cache_login))
        )
        if request.dry_run:
            return ModelSettingsStoreAclApplyResult(applied=(), would_apply=names)
        admin_password = self._secrets.read((ADMIN_PASSWORD_SECRET,)).get(
            ADMIN_PASSWORD_SECRET, ""
        )
        if not admin_password:
            raise SettingsStoreAclInputMissingError(
                f"the secret {ADMIN_PASSWORD_SECRET} has no value"
            )
        passwords = {
            logins.writer_login: self._secrets.create(
                PASSWORD_SECRET_TEMPLATE.format(role="WRITER")
            ),
            logins.reader_login: self._secrets.create(
                PASSWORD_SECRET_TEMPLATE.format(role="READER")
            ),
            logins.cache_login: self._secrets.create(
                PASSWORD_SECRET_TEMPLATE.format(role="CACHE")
            ),
        }
        client: ProtocolAclClient = self._client_factory(
            host=inputs[ADDRESS],
            port=int(inputs[PORT]),
            database=int(inputs[DATABASE]),
            username=inputs[ADMIN_LOGIN],
            password=admin_password,
        )
        for command in render_store_acl_commands(logins, passwords=passwords):
            await client.execute_command(*command)
        return ModelSettingsStoreAclApplyResult(applied=names)


__all__ = [
    "BOOTSTRAP_INPUTS",
    "HandlerSettingsStoreAclApply",
    "SettingsStoreAclInputMissingError",
]
