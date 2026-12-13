# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Approved and forbidden folders for agent writes, read from the settings store (OMN-27167).

No folder list lives in code: the lists are two settings in the `agent-write-guard` folder of the store, each a JSON
list of strings. A missing or malformed setting raises ApprovedFolderSettingsUnavailableError naming it, never a default.
"""

from __future__ import annotations

import asyncio
import json
from typing import Protocol

from pydantic import SecretStr

SETTINGS_FOLDER = "agent-write-guard"
APPROVED_SETTING = "approved_folders"
FORBIDDEN_SETTING = "forbidden_roots"


class ApprovedFolderSettingsUnavailableError(Exception):
    """A folder setting is missing or malformed."""


class ProtocolFolderSettings(Protocol):
    def approved_folders(self) -> tuple[str, ...]: ...

    def forbidden_roots(self) -> tuple[str, ...]: ...


class ProtocolFolderSettingStore(Protocol):
    async def read(self, folder: str, name: str) -> SecretStr | None: ...


class SettingStoreFolderSettings:
    """Reads the two folder lists from the injected settings store."""

    def __init__(self, store: ProtocolFolderSettingStore) -> None:
        self._store = store

    def approved_folders(self) -> tuple[str, ...]:
        return self._read(APPROVED_SETTING)

    def forbidden_roots(self) -> tuple[str, ...]:
        return self._read(FORBIDDEN_SETTING)

    def _read(self, name: str) -> tuple[str, ...]:
        secret = asyncio.run(self._store.read(SETTINGS_FOLDER, name))
        if secret is None:
            raise ApprovedFolderSettingsUnavailableError(
                f"{SETTINGS_FOLDER}/{name} is not set in the settings store"
            )
        try:
            value = json.loads(secret.get_secret_value())
        except ValueError as exc:
            raise ApprovedFolderSettingsUnavailableError(
                f"{SETTINGS_FOLDER}/{name} is not valid JSON: {exc}"
            ) from exc
        if not isinstance(value, list) or not all(
            isinstance(v, str) and v for v in value
        ):
            raise ApprovedFolderSettingsUnavailableError(
                f"{SETTINGS_FOLDER}/{name} must be a JSON list of non-empty strings"
            )
        return tuple(value)


__all__ = [
    "APPROVED_SETTING",
    "FORBIDDEN_SETTING",
    "SETTINGS_FOLDER",
    "ApprovedFolderSettingsUnavailableError",
    "ProtocolFolderSettingStore",
    "ProtocolFolderSettings",
    "SettingStoreFolderSettings",
]
