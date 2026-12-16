# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Assignees whose tickets a lane write is admitted for, read from the environment (OMN-27663).

The ticket node refuses a write other than a comment when the ticket's assignee is not
the requesting principal. A lane never carries the operator's principal, yet every
ticket a lane is placed on is the operator's, so the writing process names the
assignees it may write for. Empty by default: behaviour is unchanged when unset.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

ENV_ADMITTED_ASSIGNEES = "ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES"


def admitted_assignees(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """Casefolded assignee names from the comma separated admitted-assignee variable."""
    source = os.environ if environ is None else environ
    raw = source.get(ENV_ADMITTED_ASSIGNEES, "")
    return frozenset(item.strip().casefold() for item in raw.split(",") if item.strip())
