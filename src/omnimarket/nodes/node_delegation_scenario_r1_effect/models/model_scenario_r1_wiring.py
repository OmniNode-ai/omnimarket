# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Everything one run of scenario R1 is given: the one service its handler resolves from the container (OMN-27762)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SkipValidation

from omnimarket.handlers.delegation_scenario_runtime import (
    LedgerAppender,
    ProtocolScenarioEventSink,
)
from omnimarket.models.model_delegation_scenario import EnumScenarioTrigger
from omnimarket.nodes.node_delegation_scenario_r1_effect.models.model_scenario_r1_runtime import (
    ModelScenarioR1Runtime,
)
from omnimarket.protocols.protocol_scenario_command_runner import (
    ProtocolScenarioCommandRunner,
)


class ModelScenarioR1Wiring(BaseModel):
    """The contract's runtime block, the registry home, the run's settings and the routes a run writes to."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    runtime: ModelScenarioR1Runtime
    home: Path
    environment: Mapping[str, str]
    runner: SkipValidation[ProtocolScenarioCommandRunner]
    appender: LedgerAppender
    sink: SkipValidation[ProtocolScenarioEventSink]
    terminal_topic: str
    trigger: EnumScenarioTrigger
    clock: Callable[[], datetime]
    sleeper: Callable[[float], None]
