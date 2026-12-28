# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recovery orchestrator's block-ready reply and the ways a recovery fails (OMN-27486)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumSessionRecoveryFailure(StrEnum):
    TIMEOUT = "timeout"
    NEVER_STARTED = "never_started"
    HASH_MISMATCH = "hash_mismatch"
    ORCHESTRATOR_FAILED = "orchestrator_failed"


class ModelSessionRecoveryReply(BaseModel):
    """The rendered block and the sha256 of its bytes; other payload keys are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    block_text: str
    block_sha256: str
