# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One event a scenario run saw on the bus."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue


class ModelChainScenarioObservedEvent(BaseModel):
    """A produced event: topic, payload and the correlation ids it carried.

    ``correlation_id`` is the first id on the wire that is not the chain's, else the
    chain's. The envelope's id and the one the payload itself states are also kept
    apart, each ``None`` when the wire carries none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    payload: dict[str, JsonValue]
    correlation_id: str
    envelope_correlation_id: str | None = None
    payload_correlation_id: str | None = None
    correlation_source: Literal["payload", "runtime"]
    failure: str | None = None


__all__ = ["ModelChainScenarioObservedEvent"]
