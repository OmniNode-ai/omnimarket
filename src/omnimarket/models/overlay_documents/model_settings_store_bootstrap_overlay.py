# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay document ``settings_store_bootstrap/overlay.yaml``: where the settings store is, and nothing else (OMN-26774).

``bootstrap`` carries the inputs ``build_overlay_store`` and the ``store_valkey`` backend read, under their own names, and
the names of the admin, writer, reader and cache logins and the cache key pattern; ``secret_store`` is where the secret
store is and who this host is to it (references to the identity, never a value); ``secret_refs`` names the secret holding
each login's password and the path of the admin password. No setting and no secret value lives here, so any other key is
refused.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelSettingsStoreBootstrapInputs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=False)

    kind: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_KIND")
    address: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_ADDRESS")
    port: int = Field(ge=1, le=65535, alias="ONEX_SETTINGS_STORE_PORT")
    database: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_DATABASE")
    key_prefix: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_KEY_PREFIX")
    login: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_LOGIN")
    admin_login: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_ADMIN_LOGIN")
    writer_login: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_WRITER_LOGIN")
    reader_login: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_READER_LOGIN")
    cache_login: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_CACHE_LOGIN")
    cache_key_pattern: str = Field(
        min_length=1, alias="ONEX_SETTINGS_STORE_CACHE_KEY_PATTERN"
    )

    @model_validator(mode="after")
    def _reader_is_the_login_hosts_resolve_as(
        self,
    ) -> ModelSettingsStoreBootstrapInputs:
        if self.reader_login != self.login:
            raise ValueError(
                "ONEX_SETTINGS_STORE_READER_LOGIN must equal ONEX_SETTINGS_STORE_LOGIN: the reader login is the one hosts resolve as"
            )
        return self


class ModelSettingsStoreSecretStoreLocation(BaseModel):
    """Where the dev secret store is and the references to the identity this host reads it as; no value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str = Field(min_length=1)
    address: str = Field(min_length=1, pattern=r"^https?://")
    project_id: uuid.UUID
    environment: str = Field(min_length=1)
    root_folder: str = Field(default="/", pattern=r"^/")
    plain_http_hosts: tuple[str, ...] = ()
    identity_file: str = Field(min_length=1)
    client_id_ref: str = Field(min_length=1)
    client_secret_ref: str = Field(min_length=1)


class ModelSettingsStoreSecretRefs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    admin_path: str = Field(min_length=1, pattern=r"^/(.+/)?[^/]+$")

    writer: str = Field(min_length=1)
    reader: str = Field(min_length=1)
    cache: str = Field(min_length=1)


class ModelSettingsStoreBootstrapOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bootstrap: ModelSettingsStoreBootstrapInputs
    secret_store: ModelSettingsStoreSecretStoreLocation
    secret_refs: ModelSettingsStoreSecretRefs


__all__: list[str] = [
    "ModelSettingsStoreBootstrapInputs",
    "ModelSettingsStoreBootstrapOverlay",
    "ModelSettingsStoreSecretRefs",
    "ModelSettingsStoreSecretStoreLocation",
]
