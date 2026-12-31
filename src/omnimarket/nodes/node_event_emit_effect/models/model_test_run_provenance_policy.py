# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract settings for identifying synthetic delegation records."""

from __future__ import annotations

import re
from typing import Literal

from omnibase_core.enums.enum_delegation_traffic_class import EnumDelegationTrafficClass
from pydantic import BaseModel, ConfigDict, Field


class ModelTestRunProvenancePolicy(BaseModel):
    """The emitter's test signals and the provenance they require."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment_signals: tuple[str, ...] = Field(min_length=1)
    terminals: tuple[str, ...] = Field(min_length=1)
    test_double_identity: re.Pattern[str]
    traffic_class: Literal[EnumDelegationTrafficClass.SYNTHETIC]
    source_surface: str = Field(min_length=1)
