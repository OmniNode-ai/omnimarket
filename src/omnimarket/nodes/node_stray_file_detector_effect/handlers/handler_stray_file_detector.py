# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Report files under the forbidden roots that sit outside every approved folder (OMN-27167)."""

from __future__ import annotations

import os
from pathlib import Path

from omnimarket.handlers.delegation_scenario_settings import SecretStoreSettingsReader
from omnimarket.models.model_approved_folder_settings import (
    ApprovedFolderSettingsUnavailableError,
    ProtocolFolderSettings,
    SettingStoreFolderSettings,
)
from omnimarket.models.model_approved_folder_write import (
    ModelStrayFileDetectRequest,
    ModelStrayFileDetectResult,
)


class HandlerStrayFileDetector:
    """``handle(ModelStrayFileDetectRequest) -> ModelStrayFileDetectResult``; both lists come from the injected settings."""

    def __init__(self, folders: ProtocolFolderSettings | None = None) -> None:
        self._folders = folders or SettingStoreFolderSettings(
            SecretStoreSettingsReader()
        )

    def handle(
        self, request: ModelStrayFileDetectRequest
    ) -> ModelStrayFileDetectResult:
        del request
        try:
            approved = [Path(p).resolve() for p in self._folders.approved_folders()]
            roots = [Path(p) for p in self._folders.forbidden_roots()]
        except ApprovedFolderSettingsUnavailableError as exc:
            return ModelStrayFileDetectResult(settings_error=str(exc))
        strays: set[str] = set()
        for root in roots:
            if not root.is_dir():
                continue
            for base, dirs, names in os.walk(root, followlinks=False):
                here = Path(base).resolve()
                if any(here == a or a in here.parents for a in approved):
                    dirs[:] = []
                    continue
                for name in names:
                    path = Path(base) / name
                    if path.is_file() and not path.is_symlink():
                        strays.add(str(path))
        found = tuple(sorted(strays))
        return ModelStrayFileDetectResult(stray_paths=found, stray_count=len(found))


__all__ = ["HandlerStrayFileDetector"]
