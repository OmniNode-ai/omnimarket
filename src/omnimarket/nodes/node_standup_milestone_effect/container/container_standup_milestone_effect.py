# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler factories for node_standup_milestone_effect."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from functools import partial
from typing import Any

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.rsd_versions_row import (
    STATE_CELL,
    newest_rsd_versions_lines,
)
from omnimarket.nodes.node_standup_milestone_effect.handlers.handler_standup_milestone import (
    Fetch,
    HandlerStandupMilestone,
    LedgerFetch,
    LinearFetch,
    Runner,
    ledger_runner,
)
from omnimarket.nodes.node_standup_milestone_effect.models import (
    ModelStandupMilestoneRequest,
)
from omnimarket.nodes.node_standup_milestone_effect.models.model_standup_milestone import (
    ModelRsdVersionsRowSettings,
)

__all__ = ["create_handler_standup_milestone", "read_p0"]


def _read_rsd_versions(
    fetch: LedgerFetch,
    max_age_hours: float,
    request: ModelStandupMilestoneRequest,
    now: datetime,
) -> list[str]:
    """The newest RSD version row of the ledger with its time (OMN-28205); an unread ledger is never "no row"."""
    if not request.ledger_reader:
        return ["rsd versions: unread, the caller gave no ledger reader"]
    code, out, error = fetch(list(request.ledger_reader), STATE_CELL)
    fault = next((x for x in out.splitlines() if x.startswith("fault:")), "")
    if code or fault:
        reason = fault or error.strip() or f"exit {code}"
        return [f"rsd versions: unread, {reason.splitlines()[0]}"]
    return newest_rsd_versions_lines(out, now, max_age_hours)


def create_handler_standup_milestone(
    runner: Runner | None = None,
    fetch: Fetch | None = None,
    linear: LinearFetch | None = None,
    ledger: LedgerFetch | None = None,
    rsd_rows: LedgerFetch | None = None,
) -> HandlerStandupMilestone:
    """Build the handler with its default readers (gh, an HTTP GET, Linear's GraphQL, the caller's ledger reader), or the ones given."""
    settings = ModelRsdVersionsRowSettings.model_validate(
        load_packaged_contract_section(
            "node_standup_milestone_effect", "rsd_versions_row"
        )
    )
    return HandlerStandupMilestone(
        runner=runner,
        fetch=fetch,
        linear=linear,
        ledger=ledger,
        rsd_versions=partial(
            _read_rsd_versions,
            rsd_rows or partial(ledger_runner, kind="STATUS"),
            settings.max_age_hours,
        ),
    )


def read_p0(env: Mapping[str, str]) -> dict[str, Any]:
    """The P0 section of the milestone answer for ``env``, so a caller in another node never imports this node's models."""
    result = create_handler_standup_milestone().handle(
        ModelStandupMilestoneRequest(env=dict(env))
    )
    return dict(result.p0)
