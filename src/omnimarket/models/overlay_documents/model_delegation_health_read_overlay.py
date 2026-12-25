# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the delegation health read's settings through (OMN-23552).

Where the delegation table is: the kubectl argv, the namespace, the workload that runs the database and the database.
Nothing here has a default: an absent key refuses the load and names it. No secret lives here.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# ssh joins its arguments into one remote shell line, so every value is a single plain token.
PlainArg = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_./=@:-]+$")]
Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_]([A-Za-z0-9_.-]*)$")]


class ModelDelegationHealthReadOverlay(BaseModel):
    """The ``node_delegation_health_read_effect`` settings document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The argv that reaches the cluster with ``create`` on ``pods/exec``, for example
    #: ssh to a host that runs kubectl.
    kubectl_command: tuple[PlainArg, ...] = Field(min_length=1)
    namespace: Name
    #: ``<kind>/<name>`` of the workload kubectl execs into.
    workload: str = Field(
        pattern=r"^(deploy|deployment|statefulset|pod)/[a-z0-9]([a-z0-9.-]*[a-z0-9])?$"
    )
    database: Name
    db_user: Name
    #: The quiet window the verdict is judged over.
    quiet_minutes: int = Field(gt=0)
    timeout_seconds: int = Field(gt=0)


__all__ = ["ModelDelegationHealthReadOverlay"]
