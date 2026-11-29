# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay document ``settings_store_bootstrap/overlay.yaml``: where the settings store is, and nothing else (OMN-26774).

``bootstrap`` carries the inputs ``build_overlay_store`` and the ``store_valkey`` backend read, under their own names;
``secret_refs`` names the secret holding each login's password. No setting and no secret value lives here, so any other
key is refused.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSettingsStoreBootstrapInputs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=False)

    kind: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_KIND")
    address: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_ADDRESS")
    port: int = Field(ge=1, le=65535, alias="ONEX_SETTINGS_STORE_PORT")
    database: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_DATABASE")
    key_prefix: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_KEY_PREFIX")
    login: str = Field(min_length=1, alias="ONEX_SETTINGS_STORE_LOGIN")


class ModelSettingsStoreSecretRefs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    writer: str = Field(min_length=1)
    reader: str = Field(min_length=1)
    cache: str = Field(min_length=1)


class ModelSettingsStoreBootstrapOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bootstrap: ModelSettingsStoreBootstrapInputs
    secret_refs: ModelSettingsStoreSecretRefs


__all__: list[str] = [
    "ModelSettingsStoreBootstrapInputs",
    "ModelSettingsStoreBootstrapOverlay",
    "ModelSettingsStoreSecretRefs",
]
