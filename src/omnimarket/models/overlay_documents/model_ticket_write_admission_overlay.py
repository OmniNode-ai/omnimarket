# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_ticket_write_admission`` overlay document through (OMN-27663).

The one setting: the assignee names whose tickets a lane write is admitted for. An empty list is valid and admits no one,
which is the behaviour with no record at all. A value that is not a list is refused with nothing written.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, StrictStr


class ModelTicketWriteAdmissionOverlay(BaseModel):
    """The ``node_ticket_write_admission`` overlay document: a list of assignee names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admitted_assignees: tuple[StrictStr, ...] = ()


__all__ = ["ModelTicketWriteAdmissionOverlay"]
