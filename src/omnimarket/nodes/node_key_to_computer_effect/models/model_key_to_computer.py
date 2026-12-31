# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What goes in and out of the four routes, and their limits (OMN-28737)."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.handlers.routing.byok_provider_backends import (
    customer_provider_catalogue,
)

Environment = Literal["dev", "staging", "prod"]
#: The one way to write a request id. onex must check it before it shows a code or
#: opens a page: a browser drops what follows "#", so a longer id opens the same page.
RequestId = Annotated[
    str,
    Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ModelKeyToComputerLimits(_Frozen):
    """The API's contract gives these values; no environment variable changes them."""

    overlay_file: str = Field(pattern=r"^/")
    time_to_collect_s: int = Field(gt=0, strict=True)
    ask_every_s: int = Field(gt=0, le=60, strict=True)
    starts_per_hour: int = Field(gt=0, strict=True)
    #: The table counts to 5; a try that cannot be counted would be free.
    wrong_codes: int = Field(gt=0, le=5, strict=True)
    sign_in_max_age_s: int = Field(gt=0, strict=True)
    sign_in_ahead_s: int = Field(gt=0, strict=True)
    lock_wait_s: float = Field(gt=0)
    keep_months: int = Field(gt=0, strict=True)


class ModelKeyToComputerOverlay(BaseModel):
    """The switch file. An environment that has none has the feature off."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    environment: Environment


class ModelKeyToComputerSwitch(_Frozen):
    """Where the switch file is. ``None``: the path in the limits."""

    overlay_file: str | None = None


class ModelKeyToComputerState(_Frozen):
    """``open``: on, and the database has what it needs."""

    environment: Environment | None
    open: bool


# --- the bodies ----------------------------------------------------------------


class ModelKeyToComputerStart(_Frozen):
    provider: str = Field(max_length=100)
    public_key: str = Field(min_length=43, max_length=43)
    computer_name: str = Field(pattern=r"^[A-Za-z0-9 ._'-]{1,64}$")

    @field_validator("provider")
    @classmethod
    def _known(cls, provider: str) -> str:
        if provider not in customer_provider_catalogue():
            raise ValueError("unknown provider")
        return provider

    @field_validator("public_key")
    @classmethod
    def _thirty_two_bytes(cls, text: str) -> str:
        try:
            raw = base64.b64decode(text + "=", altchars=b"-_", validate=True)
        except binascii.Error:
            raise ValueError("not base64url") from None
        if len(raw) != 32:
            raise ValueError("not 32 bytes")
        return text


class ModelKeyToComputerStarted(_Frozen):
    request_id: RequestId
    account_id: str
    environment: Environment
    collect_secret: str
    expires_at: datetime
    ask_every_seconds: int = Field(gt=0, le=60)


class ModelKeyToComputerAnswer(_Frozen):
    answer: Literal["yes", "no"]
    code: str = Field(default="", max_length=32)


class ModelKeyToComputerAnswered(_Frozen):
    state: Literal["approved", "denied"]


class ModelKeyToComputerCollect(_Frozen):
    collect_secret: str = Field(min_length=43, max_length=43)


class ModelKeyToComputerCollected(_Frozen):
    status: Literal["waiting", "sent"]
    sealed_key: str | None = None


class ModelKeyToComputerShown(_Frozen):
    provider: str
    environment: str
    computer_name: str
    state: str
    created_at: datetime
    expires_at: datetime


# --- the same with what the API verified about the caller ------------------------


class _Call(_Frozen):
    environment: Environment
    #: From the verified credential, never from a body.
    account: str


class ModelStartCall(_Call):
    body: ModelKeyToComputerStart


class ModelAnswerCall(_Call):
    request_id: RequestId
    #: The claims of the verified token.
    claims: Mapping[str, Any]
    body: ModelKeyToComputerAnswer


class ModelCollectCall(_Call):
    request_id: RequestId
    body: ModelKeyToComputerCollect


class ModelShowCall(_Call):
    request_id: RequestId
    claims: Mapping[str, Any]
