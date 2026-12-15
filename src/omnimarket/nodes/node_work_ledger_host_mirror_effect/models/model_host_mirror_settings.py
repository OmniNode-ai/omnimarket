# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host mirror's typed settings (OMN-25537)."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelHostMirrorSettings(BaseSettings):
    """``ONEX_LEDGER_MIRROR_READ_TIMEOUT_SECONDS`` sets the bound on one ledger rows read.

    The default of 90 s is above the slowest read measured on 2026-12-14 (63.2 s, on a host at load 41 of 56 cores).
    """

    model_config = SettingsConfigDict(
        env_prefix="ONEX_LEDGER_MIRROR_", extra="ignore", frozen=True
    )

    read_timeout_seconds: float = Field(default=90.0, gt=0)
