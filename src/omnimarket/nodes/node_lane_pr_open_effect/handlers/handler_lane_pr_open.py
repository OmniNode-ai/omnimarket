# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Open the pull request a lane's ``needs=pr-open`` MSG names (OMN-27013).

A lane on another host pushes its branch and the closeout cannot open the PR from
there; it sends one MSG (needs=pr-open, repo=, branch=, body=). This consumer reads
that row, asks the duplicate check (a listed head_ref), refuses while a HOLD on the repository
is in force or unread (OMN-20548), and opens the PR through
``onex scm pr-create``, whose own duplicate guard runs again. A row of another kind,
a row that names no repo, branch or body, a PR already open and a failed create are
each answered, never dropped.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnimarket.handlers import pr_open_hold_check
from omnimarket.handlers.declared_repositories import landing_branch
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRepoRowsReader,
)

from ..models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
)
from ..protocols import ProtocolPrOpener
from ..protocols.onex_scm_pr_opener import OnexScmPrOpener

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

_CELL = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)=(.*)$", re.DOTALL)
_SEPARATOR = " | "


def row_cells(raw_row: str) -> tuple[str, dict[str, str]]:
    """The row's type and its k=v cells, up to the first free-text part."""
    parts = raw_row.strip().split(_SEPARATOR)
    if len(parts) < 3:
        return "", {}
    cells: dict[str, str] = {}
    for part in parts[2:]:
        match = _CELL.match(part)
        if match is None:
            break
        cells.setdefault(match.group(1), match.group(2))
    return parts[1].strip(), cells


class HandlerLanePrOpen:
    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _hold_reader(self) -> ProtocolLedgerRepoRowsReader:
        """The container's ledger reader; a host with none registered reads through the reader module."""
        key: type[Any] = ProtocolLedgerRepoRowsReader
        registered = self._container.get_service_optional(key)
        if isinstance(registered, ProtocolLedgerRepoRowsReader):
            return registered
        return pr_open_hold_check.default_repo_rows_reader()

    def _held(self, repo: str) -> str:
        """Why this repository takes no new pull request now; empty when none (OMN-20548)."""
        reader = self._hold_reader()
        try:
            holds = pr_open_hold_check.read_holds(repo, reader, datetime.now(UTC))
        except LedgerReadError as exc:
            return pr_open_hold_check.refusal_for_unread(repo, exc)
        return pr_open_hold_check.refusal_for_holds(repo, holds) if holds else ""

    def _opener(self) -> ProtocolPrOpener:
        """The container's PR opener; a host with none registered opens through ``onex scm``."""
        # The protocol is the container's lookup key; it is never instantiated.
        key: type[Any] = ProtocolPrOpener
        registered: ProtocolPrOpener | None = self._container.get_service_optional(key)
        return registered if registered is not None else OnexScmPrOpener()

    async def handle(self, request: ModelLanePrOpenRequest) -> ModelLanePrOpenResult:
        kind, cells = row_cells(request.raw_row)
        if kind != "MSG" or cells.get("needs") != "pr-open":
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.NOT_NEEDS_PR_OPEN
            )
        repo, branch, body = (
            cells.get("repo", ""),
            cells.get("branch", ""),
            cells.get("body", ""),
        )
        if not (repo and branch and body):
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.REFUSED,
                repo=repo,
                branch=branch,
                detail="the MSG names no repo, branch or body",
            )
        # ``onex scm pr-create`` requires --lane: the lane that asked for the pull request.
        lane = cells.get("from") or cells.get("lane", "")
        if not lane:
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.REFUSED,
                repo=repo,
                branch=branch,
                detail="the row names no lane that asked",
            )
        if not Path(body).is_file():
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.REFUSED,
                repo=repo,
                branch=branch,
                detail=f"body file {body} is not readable on this host",
            )
        opener = self._opener()
        try:
            if opener.has_open_pr(repo, branch):
                return ModelLanePrOpenResult(
                    outcome=EnumLanePrOpenOutcome.ALREADY_OPEN, repo=repo, branch=branch
                )
        except (RuntimeError, ValueError, KeyError, OSError) as exc:
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.FAILED,
                repo=repo,
                branch=branch,
                detail=f"duplicate check unread: {exc}"[-300:],
            )
        title = cells.get("title") or f"{cells.get('ticket', '')}: {branch}"
        # ``onex scm pr-create`` refuses a request with no base; a row that names none lands on the declared branch.
        try:
            base = cells.get("base") or landing_branch(repo)
        except (RuntimeError, ValueError, OSError) as exc:
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.REFUSED,
                repo=repo,
                branch=branch,
                detail=str(exc)[-300:],
            )
        if held := self._held(repo):
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.REFUSED,
                repo=repo,
                branch=branch,
                detail=held,
            )
        rc, output = opener.create_pr(repo, branch, base, title, body, lane)
        if rc == 0:
            return ModelLanePrOpenResult(
                outcome=EnumLanePrOpenOutcome.OPENED, repo=repo, branch=branch
            )
        return ModelLanePrOpenResult(
            outcome=EnumLanePrOpenOutcome.FAILED,
            repo=repo,
            branch=branch,
            detail=output[-300:],
        )
