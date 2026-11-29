# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The failure terminal a delegation leg's failure topic carries, in both shapes.

``omnibase_infra`` publishes onto a leg's declared failure topic from two
places. The consume boundary publishes ``ModelBoundaryFailureTerminal`` when a
handler fails a record for good (OMN-16812). The dispatch engine publishes
``ModelMalformedCommandTerminal`` when a command's payload fails its model's
validation (infra tag ``dev-20261128050503-277c1f2fe0b2``), and that payload is
the same wire shape plus two fields, ``topic`` and ``workflow_id``.
``ModelBoundaryFailureTerminal`` forbids extra fields, so the second shape was
refused at this orchestrator's consume boundary: the workflow stayed parked in
ROUTED and the caller waited out the whole ingress budget.

This class inherits every boundary field, so it cannot drift from the boundary's
shape, and adds only the two optional fields the malformed-command terminal
carries. ``_resolve_per_step_handler`` routes it through the
``ModelBoundaryFailureTerminal`` entry, so the three legs keep one handler.
"""

from __future__ import annotations

from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from pydantic import ConfigDict, Field


class ModelDelegationLegFailureTerminal(ModelBoundaryFailureTerminal):
    """A boundary failure terminal, or a malformed-command terminal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str | None = Field(
        default=None,
        description="Declared failure topic, stamped by the malformed-command terminal.",
    )
    workflow_id: str | None = Field(
        default=None,
        description="Workflow id the refused command carried, if any.",
    )
