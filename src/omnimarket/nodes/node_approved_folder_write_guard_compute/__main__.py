# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Plugin hook adapter: read a PreToolUse payload on stdin, print a deny decision when the write path is refused (OMN-27167).

The hook only calls this node; the approved folders come from the settings store.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from omnimarket.handlers.delegation_scenario_settings import SecretStoreSettingsReader
from omnimarket.handlers.handler_approved_folder_settings import (
    SettingStoreFolderSettings,
)
from omnimarket.models.model_approved_folder_write import ModelWritePathGuardRequest
from omnimarket.nodes.node_approved_folder_write_guard_compute.handlers.handler_write_path_guard import (
    HandlerWritePathGuard,
)

_PATH_KEYS = {
    "Write": "file_path",
    "Edit": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}


def _deny(reason: str) -> None:
    sys.stdout.write(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
        + "\n"
    )


def main() -> int:
    try:
        payload: Any = json.load(sys.stdin)
        tool = str(payload.get("tool_name"))
        tool_input = payload.get("tool_input") or {}
        path = tool_input.get(_PATH_KEYS.get(tool, ""))
        if not isinstance(path, str) or not path:
            return 0
        cwd = payload.get("cwd")
        handler = HandlerWritePathGuard(
            SettingStoreFolderSettings(SecretStoreSettingsReader())
        )
        result = handler.handle(
            ModelWritePathGuardRequest(
                path=path, cwd=cwd if isinstance(cwd, str) else None, tool=tool
            )
        )
    except (ValueError, OSError, AttributeError) as exc:
        _deny(f"REFUSED: write guard could not check the path: {exc}")
        return 0
    if not result.allowed:
        _deny(result.reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
