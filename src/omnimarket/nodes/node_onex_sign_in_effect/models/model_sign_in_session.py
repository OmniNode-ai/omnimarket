# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelSignInSession -- a person's sign-in to one environment (OMN-25070 AC8).

The two tokens are ``SecretStr`` so a session that ends up in a traceback, a
``repr()`` or a log record shows ``**********``. Everything else is not secret:
it is written by reference to ``~/.onex/config.yaml`` and the two token values
go to ``~/.onex/credentials.json`` at mode 0600.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, SecretStr

__all__ = ["ModelSignInSession"]


class ModelSignInSession(BaseModel):
    """The signed-in account, its tokens and where they are refreshed and revoked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: str = Field(min_length=1)
    issuer: str = Field(min_length=1)
    client_id: str = Field(min_length=1)
    email: str = Field(min_length=1)
    #: The person's name as the server gives it; None when it gives none.
    name: str | None = None
    subject: str = Field(min_length=1)
    token_endpoint: str = Field(min_length=1)
    revocation_endpoint: str = Field(min_length=1)
    access_token: SecretStr
    refresh_token: SecretStr
    access_expires_at: datetime
    #: True when the refresh token is a long-lived (offline) token made by ``onex login --create-token`` (OMN-26044).
    long_lived: bool = False
