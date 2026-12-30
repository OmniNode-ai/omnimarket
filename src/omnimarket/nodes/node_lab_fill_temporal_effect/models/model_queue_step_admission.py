# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and the answer of a lane queue step's admission."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)


class ModelQueueStepAdmissionRequest(BaseModel):
    """One queue verb about to run: its environment, the queue's declared settings and the store it would write."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    verb: str
    env: Mapping[str, str]
    config: Mapping[str, Any]
    store: ProtocolFloorStateStore


class ModelQueueStepAdmission(BaseModel):
    """``refused`` is empty when the step may run, and then it writes the queue through ``store``."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    store: ProtocolFloorStateStore
    refused: str = ""
