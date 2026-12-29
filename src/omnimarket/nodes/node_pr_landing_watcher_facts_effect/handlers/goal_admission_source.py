# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The file backend's reads for the goal-scope rule (OMN-28008).

The rule and scope are read settings-store first; the write logins are
the ``node_github_repo_write_effect`` document's ``comment_author_logins``, and each ticket's
parent and project from one batched Linear read per level of the tree, bounded by the rule's
``reads_per_tick``. A ticket that was not read is unread, which is never admitted.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

from omnimarket.handlers.goal_scope_overlay import (
    load_goal_ticket_rule,
    load_ticket_scope,
)
from omnimarket.models.goal_scope_admission import (
    ModelGoalCandidate,
    ModelGoalScopeAdmissionRequest,
    ModelGoalScopeAdmissionResult,
    ModelGoalTicketRule,
    ModelTicketFacts,
    ModelTicketScope,
)
from omnimarket.models.goal_scope_admission.declared_ticket import (
    declared_ticket,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_errors import (
    WatcherFactsSourceError,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    ModelGoalRuleNotLoaded,
)

_MAX_PAGE = 100
_log = logging.getLogger(__name__)
_QUERY = """
query WatcherFactsGoalTickets($numbers: [Float!], $first: Int) {
  issues(first: $first, filter: {team: {key: {eq: "OMN"}}, number: {in: $numbers}}) {
    nodes { identifier parent { identifier } project { id name } }
  }
}
"""
type Post = Callable[[str, Mapping[str, object]], Mapping[str, object]]


class GoalReadError(Exception):
    """Linear could not answer a ticket read; the tickets stay unread."""


def _ticket_facts(node: Mapping[str, object]) -> ModelTicketFacts:
    parent, project = node.get("parent"), node.get("project")
    parent = parent if isinstance(parent, dict) else {}
    project = project if isinstance(project, dict) else {}
    return ModelTicketFacts(
        parent=parent.get("identifier"),
        project_id=str(project.get("id") or ""),
        project_name=str(project.get("name") or ""),
    )


class LiveGoalAdmissionSource:
    """The goal rule's inputs, read for one pass."""

    def __init__(
        self,
        *,
        admission: Callable[
            [ModelGoalScopeAdmissionRequest], ModelGoalScopeAdmissionResult
        ],
        post: Post,
        rule: Callable[[], ModelGoalTicketRule | None] = load_goal_ticket_rule,
        scope: Callable[[], ModelTicketScope | None] = load_ticket_scope,
        write_logins: Callable[[], frozenset[str]],
    ) -> None:
        self._post, self._rule, self._scope = post, rule, scope
        self._write_logins = write_logins
        self._admission = admission

    def admit(
        self, request: ModelGoalScopeAdmissionRequest
    ) -> ModelGoalScopeAdmissionResult:
        return self._admission(request)

    def declared_write_logins(self) -> frozenset[str]:
        return self._write_logins()

    def admission_request(
        self, candidates: dict[str, ModelGoalCandidate]
    ) -> ModelGoalScopeAdmissionRequest | ModelGoalRuleNotLoaded:
        try:
            rule = self._rule()
        except ValueError as exc:
            raise WatcherFactsSourceError(f"goal rule unreadable: {exc}") from None
        try:
            scope = self._scope()
        except ValueError as exc:
            # An unusable scope is named and only the ticket rule decides: fewer
            # admitted, never more. With no rule either, nothing can decide.
            if rule is None:
                raise WatcherFactsSourceError(
                    f"ticket scope unreadable and no goal rule: {exc}"
                ) from None
            _log.warning("ticket scope unreadable, the rule alone decides: %s", exc)
            scope = None
        if rule is None and scope is None:
            return ModelGoalRuleNotLoaded()
        depth = rule.max_depth if rule is not None else 0
        reads = rule.reads_per_tick if rule is not None else 1
        roots = rule.roots if rule is not None else frozenset()
        wanted = {
            ticket
            for c in candidates.values()
            if (ticket := declared_ticket({"title": c.title, "body": c.body}))
        }
        known: dict[str, ModelTicketFacts] = {}
        unread: dict[str, str] = {}
        for _ in range(depth + 1):
            batch = sorted(wanted - known.keys() - unread.keys())[:_MAX_PAGE]
            if not batch:
                break
            if reads < 1:
                unread.update(dict.fromkeys(batch, "the tick's Linear reads are spent"))
                break
            reads -= 1
            try:
                answer = self._post(
                    _QUERY,
                    {
                        "numbers": [int(t.removeprefix("OMN-")) for t in batch],
                        "first": len(batch),
                    },
                )
            except GoalReadError as exc:
                unread.update(dict.fromkeys(batch, str(exc)))
                continue
            issues = answer.get("issues")
            nodes = issues.get("nodes") if isinstance(issues, dict) else None
            for node in nodes if isinstance(nodes, list) else []:
                known[str(node.get("identifier"))] = _ticket_facts(node)
            unread.update(
                {t: "Linear returned no such ticket" for t in batch if t not in known}
            )
            wanted |= {
                f.parent
                for t, f in known.items()
                if f.parent is not None and t not in roots
            }
        return ModelGoalScopeAdmissionRequest(
            candidates=candidates,
            rule=rule,
            scope=scope,
            ticket_facts=known,
            unread_tickets=unread,
        )


__all__: list[str] = [
    "GoalReadError",
    "LiveGoalAdmissionSource",
]
