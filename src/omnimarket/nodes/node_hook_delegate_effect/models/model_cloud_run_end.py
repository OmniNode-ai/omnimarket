# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cloud run that has ended, and what the hook does then (OMN-27629)."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_hook_delegate_effect.models.model_hook_delegate import (
    ModelDelegateCliRun,
)


@dataclass(frozen=True)
class CloudOutcome:
    """What the cloud did with one prompt."""

    answer: str = ""
    model: str = ""
    run_id: str = ""
    where: str = ""
    #: One plain line for the person, or "".
    line: str = ""
    #: The cloud never took the task, or it ended with a failure for which onex runs the
    #: prompt on this computer (C1, C3, C5). False also when nobody can know.
    run_here: bool = False


class ModelCloudRunEnd(BaseModel):
    """How `onex cloud delegate` ended, and the place that it was asked for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ran: ModelDelegateCliRun
    #: The saved name of the environment, the name that a person reads, and its flag.
    name: str
    where: str
    flag: str
    #: The line for a person who signed out after the check before the run.
    signed_out: str
