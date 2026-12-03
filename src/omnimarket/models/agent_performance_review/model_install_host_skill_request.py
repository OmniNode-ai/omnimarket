# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request to install a packaged host skill."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelInstallHostSkillRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    project: Path
