# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input, output and settings of the lab alarm delivery probe (OMN-26619).

Shared because the caller (a lab roll step) is another node than the one that owns the probe handler.
"""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EnumDeliveryProbeVerdict(StrEnum):
    PASSED = "passed"
    REFUSED = "refused"


class EnumDeliveryProbeStep(StrEnum):
    """The step a refused probe failed at."""

    #: The request could not be put on the bus (no connection, publish refused).
    REQUEST = "request"
    #: No readable completed event of this request inside the declared time.
    COMPLETION = "completion"
    #: The delivery did not read channel delivered.
    CHANNEL = "channel"
    #: The channel does not return the post, or the post policy kept it from posting.
    READ_BACK = "read_back"
    #: The delivery did not read ledger delivered.
    LEDGER = "ledger"


class ModelDeliveryProbeSettings(BaseModel):
    """The ``delivery_probe`` block of the delivery node's contract; no key has a default in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    condition: str = Field(min_length=1)
    #: The bus lane whose running member is probed; the lane declaration names the broker.
    bus_lane: str = Field(min_length=1)
    #: The declared time the completed event of the request must arrive inside.
    reply_timeout_seconds: float = Field(gt=0)
    #: Longest one channel read-back or delete call may take.
    channel_timeout_seconds: float = Field(gt=0)


class ModelDeliveryProbeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    #: The rolled image tag, sent as the test alarm's subject. The delivery posts a subject once per episode and
    #: writes one ledger row per dedupe window, so a tag probed again inside that window is refused.
    image_tag: str = Field(min_length=1)


class ModelDeliveryProbeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    image_tag: str
    verdict: EnumDeliveryProbeVerdict
    failed_step: EnumDeliveryProbeStep | None = None
    reason: str = ""
    #: The delivery's own channel and ledger step values, empty when no completed event was read.
    channel: str = ""
    ledger: str = ""
    channel_ref: str = ""
    #: True when the test post was removed from the channel.
    post_deleted: bool = False
    #: Why the test post could not be removed. It does not change the verdict: the alarm did arrive.
    cleanup_failure: str = ""


__all__ = [
    "EnumDeliveryProbeStep",
    "EnumDeliveryProbeVerdict",
    "ModelDeliveryProbeRequest",
    "ModelDeliveryProbeResult",
    "ModelDeliveryProbeSettings",
]
