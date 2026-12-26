# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane create that carries a ``Diagnosis:`` line also names its fix site (OMN-27922)."""

from __future__ import annotations

import pytest

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
)
from omnimarket.nodes.node_create_ticket.handlers.core_ticket_guard import (
    CoreTicketGuard,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    TicketGuardRefusedError,
)

pytestmark = pytest.mark.unit

_DIAGNOSED = (
    "Gate: C7\n\n"
    "Diagnosis: src/omnimarket/nodes/node_create_ticket/handlers/core_ticket_guard.py:74\n\n"
    "## Acceptance criteria\n"
    "- [ ] AC1: the check works -- falsifier: uv run pytest tests/unit/test_x.py -q\n"
    "- [ ] AC2: integrated: the check runs on the dev lane"
    " -- falsifier: one request on the dev lane and its reply read back\n"
)
_FIX_SITE = (
    "Fix-site: omnimarket@dev:"
    "src/omnimarket/nodes/node_create_ticket/handlers/core_ticket_guard.py\n"
)


def _dry_create(description: str) -> str:
    result = HandlerCreateTicket(lane_id="fix-site-lane").handle(
        ModelCreateTicketRequest(
            operation=EnumTicketOperation.CREATE,
            title="Name the fix site",
            description=description,
            parent="OMN-22847",
            dry_run=True,
        )
    )
    return result.status


def test_fix_site_missing_then_present() -> None:
    with pytest.raises(TicketGuardRefusedError) as refused:
        _dry_create(_DIAGNOSED)

    assert refused.value.finding_codes == ["fix_site_missing"]
    assert "`Fix-site: <repo>@<base>:<path>`" in str(refused.value)

    assert _dry_create(f"{_DIAGNOSED}\n{_FIX_SITE}") == "dry_run"


def test_an_update_of_a_diagnosed_ticket_is_not_asked_for_a_fix_site() -> None:
    guard = CoreTicketGuard("fix-site-lane")
    create: dict[str, object] = {
        "title": "Name the fix site",
        "description": _DIAGNOSED,
    }

    assert "fix_site_missing" in guard.check(create).finding_codes
    update = guard.check({**create, "id": "OMN-22847"})
    assert "fix_site_missing" not in update.finding_codes
