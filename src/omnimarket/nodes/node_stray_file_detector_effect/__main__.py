# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the stray file detector and print its typed result as JSON; exit 1 when strays or a settings error are reported (OMN-27167)."""

from __future__ import annotations

import sys

from omnimarket.handlers.delegation_scenario_settings import SecretStoreSettingsReader
from omnimarket.handlers.handler_approved_folder_settings import (
    SettingStoreFolderSettings,
)
from omnimarket.models.model_approved_folder_write import ModelStrayFileDetectRequest
from omnimarket.nodes.node_stray_file_detector_effect.handlers.handler_stray_file_detector import (
    HandlerStrayFileDetector,
)


def main() -> int:
    result = HandlerStrayFileDetector(
        SettingStoreFolderSettings(SecretStoreSettingsReader())
    ).handle(ModelStrayFileDetectRequest())
    sys.stdout.write(result.model_dump_json() + "\n")
    return 1 if result.stray_count or result.settings_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
