# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One step the orchestrator sends: which step, on which run, with its delegation request."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.model_delegated_code_edit import ModelDelegatedCodeEditRequest
from omnimarket.models.red_check_repair.model_red_check_reducer import (
    ModelRedCheckState,
)
from omnimarket.models.red_check_repair.model_red_check_repair_request import (
    ModelRedCheckRepairRequest,
)

RedCheckStep = Literal[
    "read_failure",
    "pick_files",
    "send_code_edit",
    "run_test",
    "push_draft",
    "send_reading",
    "record",
]


class ModelRedCheckStepCommand(BaseModel):
    """A model step carries exactly one delegation request; every other step none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: RedCheckStep
    run: ModelRedCheckRepairRequest
    state: ModelRedCheckState
    code_edit: ModelDelegatedCodeEditRequest | None = None
    reading: ModelDelegateSkillRequest | None = None
