# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The compute node's contract path to the shared operator ask register models (OMN-27725)."""

from pydantic import Field

from omnimarket.models.operator_ask_register import (
    ActionKind,
    ModelOperatorAskAction,
    ModelOperatorAskRegisterResult,
    ModelOperatorAskRow,
    ModelOperatorLedgerRow,
    StepKind,
)
from omnimarket.models.operator_ask_register import (
    ModelOperatorAskRegisterRequest as ModelOperatorAskRegisterRequestShared,
)


class ModelOperatorAskRegisterRequest(ModelOperatorAskRegisterRequestShared):
    """The compute node's request: the shared shape with this node's re-ask default."""

    reask_hours: int = Field(default=24, ge=1)


__all__ = [
    "ActionKind",
    "ModelOperatorAskAction",
    "ModelOperatorAskRegisterRequest",
    "ModelOperatorAskRegisterResult",
    "ModelOperatorAskRow",
    "ModelOperatorLedgerRow",
    "StepKind",
]
