# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pull cursor: the next bus offset per partition, in a form the machine stores and sends back unread.

It is the only progress there is. The service keeps none, so the same cursor names the same place after a restart. It
grants nothing: the tenant of every topic read comes from the verified token, and a cursor that was made for another
tenant or another machine is refused, because using it would skip records of this one.
"""

from __future__ import annotations

import base64
import binascii
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

_Offset = Annotated[int, Field(ge=0)]


class CursorRefusedError(ValueError):
    """The cursor is not one this door made for this tenant and machine."""


class ModelPullCursor(BaseModel):
    """``next_offsets`` maps a canonical topic to the next offset of each of its partitions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    tenant_id: str
    runtime_id: str
    next_offsets: dict[str, dict[_Offset, _Offset]]


def encode_cursor(cursor: ModelPullCursor) -> str:
    raw = cursor.model_dump_json().encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(text: str, *, tenant_id: str, runtime_id: str) -> ModelPullCursor:
    padded = text + "=" * (-len(text) % 4)
    try:
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        cursor = ModelPullCursor.model_validate_json(raw)
    except (binascii.Error, ValueError, ValidationError):
        raise CursorRefusedError("cursor-invalid") from None
    if cursor.tenant_id != tenant_id or cursor.runtime_id != runtime_id:
        raise CursorRefusedError("cursor-invalid")
    return cursor


__all__ = ["CursorRefusedError", "ModelPullCursor", "decode_cursor", "encode_cursor"]
