# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Result of installing a packaged host skill."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelInstallHostSkillResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: Path
