# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input of the principal grant audit handler (OMN-21622)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelPrincipalGrantAuditRequest(BaseModel):
    """One principal grant audit pass.

    registry_root is the registry the ledger path resolves against; dry_run builds and
    returns the argv and runs nothing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_root: Path
    dry_run: bool = False
