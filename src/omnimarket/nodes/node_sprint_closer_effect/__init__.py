# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Sprint closer: read each open sprint ticket against its checks and set Done only on a pass."""

from omnimarket.models.model_requirement_report import ModelRequirementReport


def report_requirements(ticket_text: str) -> ModelRequirementReport:
    """The requirement_report operation, for callers outside this node (OMN-28564).

    The closer's readers are loaded on the call, so importing this package loads none of them.
    A reader that cannot be loaded or that raises is the caller's to report as unavailable.
    """
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_requirements import (
        report_requirements as read,
    )

    return read(ticket_text)


__all__ = ["report_requirements"]
