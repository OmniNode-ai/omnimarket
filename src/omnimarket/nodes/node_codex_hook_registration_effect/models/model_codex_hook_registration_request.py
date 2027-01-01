# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The paths and apply decision for one Codex hook registration (OMN-18759).

Model ownership: PRIVATE to omnimarket.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ModelCodexHookRegistrationRequest(BaseModel):
    """The plugin source, user hooks directory and injected backup timestamp."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plugin_root: Path = Field(description="Absolute path to the onex plugin directory.")
    codex_home: Path = Field(description="Absolute path to the Codex user directory.")
    apply: bool = Field(default=False, description="Write missing hooks when true.")
    state_dir: Path | None = Field(
        default=None,
        description=(
            "Absolute path of the state folder the host's hook drainer reads. "
            "Set, it is pinned on each command as ONEX_STATE_DIR."
        ),
    )
    now: datetime = Field(
        description="Injected clock value, used only to name the backup."
    )

    @field_validator("plugin_root", "codex_home", "state_dir")
    @classmethod
    def validate_absolute_path(cls, value: Path | None) -> Path | None:
        """Require explicit absolute paths for every filesystem operand."""
        if value is not None and not value.is_absolute():
            message = "path must be absolute"
            raise ValueError(message)
        return value
