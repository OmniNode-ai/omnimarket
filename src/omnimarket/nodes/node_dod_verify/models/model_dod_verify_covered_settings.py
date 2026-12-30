# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed setting behind the covered-verdict window of dod-verify (OMN-27919)."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelDodVerifyCoveredSettings(BaseSettings):
    """``DOD_VERIFY_COVERED_WINDOW_S`` is the seconds a verified verdict answers repeat start records.

    Empty or unusable means no window: every record verifies. It is held as text so a malformed
    value is no window rather than a refusal to build the settings.
    """

    model_config = SettingsConfigDict(
        env_prefix="DOD_VERIFY_", extra="ignore", frozen=True
    )

    covered_window_s: str = Field(default="")
