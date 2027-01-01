# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which open changes are ours, read from the PR watcher snapshot on this host (OMN-28116).

Ours are the operator's and those of the declared write logins: a lane opens its change through the write node's bot
account. Any other bot is somebody else. No readable snapshot names none.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from omnimarket.handlers.declared_write_logins import login_key
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    WATCHER_STATE_ENV,
    OpenChanges,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_open_changes_of_ours import (
    WRITE_LOGINS_RECORD,
    ModelDeclaredWriteLogins,
    ModelOpenChangeOfOurs,
    ModelOpenChangesOfOurs,
    ModelOpenChangesOfOursRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_owed_criteria import (
    ModelOwedCriteriaRequest,
    ModelOwedCriteriaResult,
    ModelOwedLine,
)


class HandlerOpenChangesOfOurs:
    """Reads the snapshot once and answers each open change that is ours."""

    def handle(
        self,
        request: ModelOpenChangesOfOursRequest,
        *,
        write_logins: Callable[[], Collection[str]] | None = None,
    ) -> ModelOpenChangesOfOurs:
        """The declared logins are read only when a bot has an open change; with none declared no bot's change counts."""
        try:
            state = (
                json.loads(Path(request.snapshot).read_text())
                if request.snapshot
                else {}
            )
            operator = str(state.get("operator") or "")
            records = dict(state.get("prs") or {})
        except (OSError, ValueError, AttributeError, TypeError):
            return ModelOpenChangesOfOurs()
        opened: dict[str, Mapping[str, object]] = {}
        unreadable = 0
        for ref, record in records.items():
            facts = record.get("facts") if isinstance(record, Mapping) else record
            if isinstance(facts, Mapping):
                if str(facts.get("state") or "").upper() == "OPEN":
                    opened[str(ref)] = facts
            elif facts:
                unreadable += 1
        if unreadable:
            logging.getLogger(__name__).warning(
                "%d changes of the snapshot cannot be read and are not counted",
                unreadable,
            )
        bots = sum(facts.get("author_is_bot") is True for facts in opened.values())
        declared = (write_logins or self.declared_logins)() if bots else ()
        if bots and not declared:
            logging.getLogger(__name__).warning(
                "no write login is declared: %d open changes of bots are not counted",
                bots,
            )
        return ModelOpenChangesOfOurs(
            changes=tuple(
                ModelOpenChangeOfOurs(
                    ref=ref,
                    repo=str(facts.get("repo") or ""),
                    names=f"{facts.get('title', '')} {facts.get('head_ref', '')}",
                )
                for ref, facts in sorted(opened.items())
                if self.opened_by_us(facts, operator, declared)
            ),
            bots_unjudged=0 if declared else bots,
            unreadable=unreadable,
        )

    def declared_logins(
        self, environ: Mapping[str, str] | None = None
    ) -> frozenset[str]:
        """The logins our write node opens changes with, from the settings store; none when it does not answer."""
        try:
            found = load_store_setting(
                WRITE_LOGINS_RECORD,
                ModelDeclaredWriteLogins,
                environ,
                default=ModelDeclaredWriteLogins(),
            )
        except (NodeOverlayError, ValueError) as exc:
            logging.getLogger(__name__).warning(
                "write logins unreadable: %s", type(exc).__name__
            )
            return frozenset()
        return frozenset(found.comment_author_logins)

    def opened_by_us(
        self, facts: Mapping[str, object], operator: str, write_logins: Collection[str]
    ) -> bool:
        """A change of the operator's own login, or of a bot whose login is declared a writer of ours."""
        author = str(facts.get("author") or "")
        if operator and author == operator:
            return True
        key = login_key(author)
        return (
            facts.get("author_is_bot") is True
            and bool(key)
            and key in {login_key(each) for each in write_logins}
        )

    def reader(
        self,
        environ: Mapping[str, str],
        *,
        write_logins: Callable[[], Collection[str]] | None = None,
    ) -> OpenChanges:
        """``open_changes(ticket, repo)``: the open changes of ours that name the ticket."""
        snapshot = environ.get(WATCHER_STATE_ENV, "").strip()
        ours = self.handle(
            ModelOpenChangesOfOursRequest(snapshot=snapshot),
            write_logins=write_logins or (lambda: self.declared_logins(environ)),
        )

        def open_changes(ticket: str, repo: str) -> tuple[str, ...]:
            mark = re.compile(rf"(?<![\w-]){re.escape(ticket)}(?!\d)", re.IGNORECASE)
            return tuple(
                each.ref
                for each in ours.changes
                if each.repo == repo and mark.search(each.names)
            )

        return open_changes

    def recheck(
        self,
        request: ModelOwedCriteriaRequest,
        result: ModelOwedCriteriaResult,
        open_changes: OpenChanges,
        environ: Mapping[str, str],
    ) -> tuple[tuple[ModelOwedLine, ...], list[str], OpenChanges]:
        """The owed lines still to load, each merge left for a later pass as ``<change> behind <open>``, and the
        reader the load judges by. A change may open while the tickets are read: its line waits like the others, and
        the load asks the same snapshot, so it refuses none of these lines for an open change."""
        lined = {line.change for line in result.lines}
        now_open = self.reader(environ) if lined else open_changes
        behind = {
            change.key: found
            for change in request.merged
            if change.key not in request.settled
            and (
                found := open_changes(change.ticket, change.repo)
                or (now_open(change.ticket, change.repo) if change.key in lined else ())
            )
        }
        return (
            tuple(line for line in result.lines if line.change not in behind),
            [f"{key} behind {', '.join(found)}" for key, found in behind.items()],
            now_open,
        )

    def deferred_by(self, read: Callable[[], Mapping[str, Any]]) -> tuple[str, ...]:
        """What one owed read deferred. A read that fails never stops the plan: its class stands in the answer."""
        try:
            answer = read()
        except (OSError, RuntimeError, ValueError) as exc:
            sys.stderr.write(f"lane-queue OWED-FAILED {type(exc).__name__}: {exc}\n")
            return (f"pass failed: {type(exc).__name__}",)
        for ticket in answer["unread"]:
            sys.stderr.write(f"lane-queue OWED-UNREAD {ticket}\n")
        return tuple(answer["deferred"])


watcher_open_changes_reader = HandlerOpenChangesOfOurs().reader

__all__ = ["HandlerOpenChangesOfOurs", "watcher_open_changes_reader"]
