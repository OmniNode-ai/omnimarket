# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Answer allow or refuse for one agent file-write path (OMN-27167, operator ruling 2026-12-10T14:20:16Z)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.handlers.delegation_scenario_settings import SecretStoreSettingsReader
from omnimarket.models.model_approved_folder_settings import (
    ApprovedFolderSettingsUnavailableError,
    ProtocolFolderSettings,
    SettingStoreFolderSettings,
)
from omnimarket.models.model_approved_folder_write import (
    ModelWritePathGuardRequest,
    ModelWritePathGuardResult,
)

RULING = "operator ruling 2026-12-10T14:20:16Z: agents write only into approved folders"


class HandlerWritePathGuard:
    """``handle(ModelWritePathGuardRequest) -> ModelWritePathGuardResult``; the approved list is injected from the settings store."""

    def __init__(self, folders: ProtocolFolderSettings | None = None) -> None:
        self._folders = folders or SettingStoreFolderSettings(
            SecretStoreSettingsReader()
        )

    def handle(self, request: ModelWritePathGuardRequest) -> ModelWritePathGuardResult:
        target = Path(request.path)
        if not target.is_absolute() and request.cwd:
            target = Path(request.cwd) / target
        resolved = target.resolve()
        try:
            approved = [Path(p).resolve() for p in self._folders.approved_folders()]
        except ApprovedFolderSettingsUnavailableError as exc:
            return ModelWritePathGuardResult(
                allowed=False,
                reason=f"REFUSED: approved folders unreadable: {exc}",
                resolved_path=str(resolved),
            )
        for folder in approved:
            if resolved == folder or folder in resolved.parents:
                return ModelWritePathGuardResult(
                    allowed=True,
                    reason=f"allowed: under approved folder {folder}",
                    resolved_path=str(resolved),
                )
        return ModelWritePathGuardResult(
            allowed=False,
            reason=(
                f"REFUSED: {resolved} is outside every approved folder for agent writes "
                f"({RULING}). Write under an approved folder."
            ),
            resolved_path=str(resolved),
        )


__all__ = ["HandlerWritePathGuard"]
