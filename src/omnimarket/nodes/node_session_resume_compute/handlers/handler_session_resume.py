# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Session recovery over the rolling ledger, bound to the session's principals.

The session is bound first, through the team identity declaration (``omnimarket.handlers.session_scope``).
Then one operation runs:

* ``dangling``: every CLAIM no later row closes, each with the principal that wrote it and an
  ``owner`` of ``own`` or ``foreign``; the PRs they name; and the reconciler mode the session may
  run (``apply`` for an operator session outside a dry run, ``report`` otherwise and always for a
  member).
* ``close``: the TERMINAL that closes one stopped lane's CLAIM on its behalf.
* ``relaunch``: the relaunched lane's CLAIM template, or the landing-lane route.

A member session is refused ``close`` and ``relaunch`` (and so the landing notice the route leads
to) for any CLAIM that is not its own. Nothing here appends to the ledger.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node
from omnimarket.handlers.session_scope import bind_session_scope
from omnimarket.models.session_scope import ModelSessionScope

from ..models.model_session_resume import (
    ModelSessionResumeRequest,
    ModelSessionResumeResult,
)
from .dangling import dangling, dangling_prs, ledger_from_rows
from .rows import RefusalError, close_row, landing_route, relaunch_row, require_owned

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
#: The reader name the deployment's reader overlay moves onto the bus.
LEDGER_READER = "session-resume"
DANGLING_WINDOW = timedelta(days=7)

ProtocolRowsReader = Callable[[datetime], Iterable[str]]


def _stamp_of(value: str) -> datetime:
    """The instant a stamp, or a ``<stamp>-<lane>`` id, names."""
    return datetime.strptime(value[:20], STAMP_FORMAT).replace(tzinfo=UTC)


def _rows_via_bus(since: datetime) -> Iterable[str]:
    return read_ledger_rows_range_via_node(LEDGER_READER, since)


def reconciler_mode(
    scope: ModelSessionScope, *, dry_run: bool
) -> Literal["apply", "report"]:
    """``apply`` only for an operator session outside a dry run; a member reports, never applies."""
    return "apply" if scope.is_operator and not dry_run else "report"


class HandlerSessionResume:
    """Takes the rows reader as a constructor parameter; the default is the rows loader over the bus."""

    def __init__(self, rows_reader: ProtocolRowsReader | None = None) -> None:
        self._rows_reader = rows_reader or _rows_via_bus

    def handle(self, request: ModelSessionResumeRequest) -> ModelSessionResumeResult:
        scope = bind_session_scope(request.identity_claims, request.overlay_roots)
        base = {
            "operation": request.operation,
            "scope": scope,
            "reconciler_mode": reconciler_mode(scope, dry_run=request.dry_run),
        }
        now = request.now or datetime.now(UTC).strftime(STAMP_FORMAT)
        since = request.since or (_stamp_of(now) - DANGLING_WINDOW).strftime(
            STAMP_FORMAT
        )
        claim = (
            request.close.dead_claim
            if request.operation == "close" and request.close is not None
            else request.relaunch.dead_claim
            if request.operation == "relaunch" and request.relaunch is not None
            else since
        )
        try:  # an LCT1 claim token names no instant: the window then starts at ``since``
            window_start = _stamp_of(min(since, claim))
        except ValueError:
            window_start = _stamp_of(since)
        try:
            ledger = ledger_from_rows(self._rows_reader(window_start))
        except LedgerRowsUnreadableError as exc:
            return ModelSessionResumeResult(
                **base, status="error", reason=f"ledger rows unreadable: {exc}"
            )
        if request.operation == "dangling":
            items, notes, summary = dangling(ledger, scope, since=since, t0=request.t0)
            prs, pr_notes = dangling_prs(items)
            return ModelSessionResumeResult(
                **base,
                status="ok",
                dangling=tuple(items),
                prs=tuple(prs),
                notes=tuple(notes + pr_notes),
                summary=summary,
            )
        try:
            if request.operation == "close":
                if request.close is None:
                    raise RefusalError("operation close needs a close spec")
                spec = request.close
                require_owned(scope, ledger, spec.dead_claim, spec.dead_lane)
                return ModelSessionResumeResult(
                    **base, status="ok", row=close_row(spec, now)
                )
            if request.relaunch is None:
                raise RefusalError("operation relaunch needs a relaunch spec")
            relaunch = request.relaunch
            require_owned(scope, ledger, relaunch.dead_claim, relaunch.dead_lane)
            route = landing_route(relaunch)
            if route:
                return ModelSessionResumeResult(
                    **base,
                    status="ok",
                    route="landing-lane",
                    reason=f"{route}; do not relaunch and do not close its CLAIM. Send "
                    f"{relaunch.landing_lane} one notice MSG (verdict landing-notified)",
                )
            return ModelSessionResumeResult(
                **base, status="ok", route="relaunch", row=relaunch_row(relaunch)
            )
        except RefusalError as exc:
            return ModelSessionResumeResult(**base, status="refused", reason=str(exc))
