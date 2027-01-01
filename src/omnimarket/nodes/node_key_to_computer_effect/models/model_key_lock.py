# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lock takes and gives (OMN-28737)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, SecretStr


class ModelKeyToLock(BaseModel):
    """One key, the public key of the computer it goes to, and what the lock is bound to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: SecretStr
    public_key: str
    environment: str
    account: str
    request_id: str
    provider: str


class ModelLockedKey(BaseModel):
    """The key, locked: base64url without padding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sealed_key: str
