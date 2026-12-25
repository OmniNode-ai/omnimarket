# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host mirror's typed settings (OMN-25537)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)

_DELIVERY = cast(
    "dict[str, int]",
    lay_contract_section_under("node_work_ledger_host_mirror_effect", "delivery", {}),
)


class ModelHostMirrorSettings(BaseSettings):
    """``ONEX_LEDGER_MIRROR_READ_TIMEOUT_SECONDS`` sets the bound on one ledger rows read.

    The default of 90 s is above the slowest read measured on 2026-12-14 (63.2 s, on a host at load 41 of 56 cores).
    """

    model_config = SettingsConfigDict(
        env_prefix="ONEX_LEDGER_MIRROR_", extra="ignore", frozen=True
    )

    read_timeout_seconds: float = Field(default=90.0, gt=0)
    # Rows per page of the lines-only snapshot read (``ONEX_LEDGER_MIRROR_SNAPSHOT_PAGE_SIZE``). Measured 2026-12-24:
    # 1227 rows of a 6 hour window answered as 834 KB of lines, under the read node's 917516 byte bound.
    snapshot_page_size: int = Field(
        default=int(_DELIVERY["snapshot_page_size"]), ge=1, le=5000
    )
    # A directory another tick on this machine keeps mirror files in (``ONEX_LEDGER_MIRROR_SEED_FROM``, OMN-19998). A tick
    # with no mirror of its own copies its window from there and reads the record only when that copy cannot serve.
    seed_from: Path | None = None
