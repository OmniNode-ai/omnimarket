"""HandlerCreateTicket — the one ticket node: create, read, comment and transition.

OMN-20595: lab lanes have no Linear connector, so this node is how they file,
read and comment on tickets.

* ``create`` sends the caller's description to Linear unchanged, after the
  installed omniclaude ticket-creation guard (OMN-17942) admits it. The guard
  runs as a subprocess: the plugin's decision core is standard library only and
  lives in the omniclaude plugin, which this package cannot import. A create
  for which no guard is found, or which the guard refuses or cannot decide, is
  refused before any Linear call. Moving the guard into a shared package is an
  architecture change and is not done here.
* ``transition`` moves a ticket to a named workflow state. The state name is
  resolved to its Linear id for the ticket's own team, the installed guard
  judges the exact update payload first (same refusal and no-guard behaviour as
  a create), and the write goes through the adapter's ``update_issue``, whose
  own Done-write gate still applies.
* ``clear_project`` and ``repair_project`` clear a project Linear copied from a parent (OMN-21723);
  see ``handler_ticket_project``. Every create sends an explicit null project, reads the new ticket back and clears a project still set.
* ``read`` and ``comment`` go through the omnibase_infra Linear project-tracker
  adapter (``AdapterLinearGraphQLProjectTracker``), constructed with the
  contract-declared key, so a missing key fails loud instead of reaching a stub.

OMN-14547: prior to this change, the handler always returned
``status="created"`` with an empty ``ticket_id`` — a fake-success facade that
never touched the Linear API. This is fixed two ways:

1. Fail-closed: a create response with an empty ``ticket_id`` (from Linear or
   from an injected test double) raises instead of being reported as success.
2. Real call: the non-dry-run, validation-clean path now calls the Linear
   GraphQL ``issueCreate`` mutation through :class:`LinearTicketHttpGateway`,
   resolving the target team by name and (when given) the parent issue by
   identifier — following the same embedded-client pattern already used by
   ``node_repo_health_repair_effect`` and ``node_linear_triage`` in this repo.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.error
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol, cast, runtime_checkable
from uuid import UUID

import yaml
from omnibase_infra.adapters.project_tracker.linear_graphql_project_tracker_adapter import (
    AdapterLinearGraphQLProjectTracker,
)
from omnibase_infra.handlers.done_write_receipt_guard import (
    DoneWriteReceiptGuard,
    DoneWriteRefusedError,
)
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.handlers.handler_lane_intake import (
    ModelLaneIntakePolicy,
    declared_lane,
    lane_caller,
    resolve_label_id,
    stamp_description,
)
from omnimarket.handlers.handler_lane_write_identity import (
    ModelLaneWriteIdentity,
    assert_linear_principal_is_actor,
)
from omnimarket.handlers.ticket.ticket_snapshot_query import (
    GUARDED_HISTORY_QUERY,
    GUARDED_LAST_QUERY,
    GUARDED_TARGET_QUERY,
    HISTORY_PAGE_QUERY,
    JUDGING_SNAPSHOT_QUERY,
    SNAPSHOT_QUERY,
    ProtocolLinearPoster,
    history_page,
    is_rate_limit,
    post_query,
    retry_at_from_headers,
    retry_at_of,
    snapshot_from,
)
from omnimarket.handlers.ticket_guard_locator import (
    TicketGuardUnavailableError,
    locate_ticket_guard,
)
from omnimarket.handlers.ticket_read_batch_bound import (
    comment_page_limit,
    read_batch_concurrency,
    read_copy_max_age_ceiling,
)
from omnimarket.handlers.ticket_read_copies import (
    SHARED_TICKET_READ_COPIES,
    TicketReadCopies,
)
from omnimarket.handlers.ticket_write_admission import admitted_assignees
from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.models.model_guarded_done import (
    EnumExpectedMatch,
    EnumFieldReading,
    EnumGuardedAnswer,
    ModelExpectedTicket,
    ModelFieldSeen,
    ModelJudgedTicketSeen,
)
from omnimarket.models.model_requirement_report import (
    EnumRequirementReportStatus,
    ModelRequirementReport,
)
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
    ModelTicketBatchEntry,
    ModelTicketChild,
    ModelTicketCommentEntry,
    ModelTicketSearchEntry,
    ModelTicketStateTransition,
)
from omnimarket.models.model_ticket_snapshot import ModelTicketSnapshot
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretResolutionError,
)
from omnimarket.models.ticket_rate_limit import TicketRateLimitedError
from omnimarket.nodes.contract_topics import contract_secret_ref
from omnimarket.nodes.node_create_ticket.handlers.core_ticket_criteria import (
    edit_criterion,
    insert_criterion,
)
from omnimarket.nodes.node_create_ticket.handlers.core_ticket_draft import (
    DraftIssueCreateRefusedError,
    DraftTicketCreate,
    ModelLinearDraftIssue,
    ProtocolLinearDraftTicketGateway,
)
from omnimarket.nodes.node_create_ticket.handlers.handler_ticket_project import (
    HandlerTicketProject,
    LinearTicketProjectGateway,
    TicketProjectGatewayProtocol,
    clear_inherited_project,
)

# Seam signal keyword sets
_SEAM_TOPICS = {"kafka", "topic", "consumer", "producer", "event bus", "redpanda"}
_SEAM_API = {"api", "endpoint", "rest", "graphql", "webhook", "http"}
_SEAM_DB = {"database", "postgres", "migration", "schema", "table", "sql"}
_SEAM_INFRA = {"docker", "deploy", "k8s", "kubernetes", "infra", "compose"}

_PARENT_RE = re.compile(r"^OMN-\d+$")

_CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"


_LOG = logging.getLogger(__name__)


def _contract_linear_graphql_url(contract_path: Path) -> str:
    """Return the contract-declared Linear GraphQL endpoint.

    Mirrors ``node_repo_health_repair_effect``'s helper of the same name —
    the URL-authority gate (OMN-12818) requires connection targets to
    resolve from a contract, not a bare module-level literal.
    """
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{contract_path} must contain a mapping")
    integrations = raw.get("integrations")
    if not isinstance(integrations, dict):
        raise ValueError(f"{contract_path} missing integrations mapping")
    linear = integrations.get("linear")
    if not isinstance(linear, dict):
        raise ValueError(f"{contract_path} missing integrations.linear mapping")
    graphql_url = linear.get("graphql_url_ref")
    if not isinstance(graphql_url, str) or not graphql_url.strip():
        raise ValueError(
            f"{contract_path} integrations.linear.graphql_url_ref must be set"
        )
    return service_endpoint_url(graphql_url)


_LINEAR_GRAPHQL_URL = _contract_linear_graphql_url(_CONTRACT_PATH)


_TEAM_QUERY = """
query GetTeamByName($name: String!) {
  teams(filter: { name: { eq: $name } }) {
    nodes { id }
  }
}
"""

_BACKLOG_STATE_QUERY = """
query GetBacklogState($teamId: ID!) {
  workflowStates(filter: { team: { id: { eq: $teamId } }, name: { eq: "Backlog" } }) {
    nodes { id }
  }
}
"""

_PROJECT_OPEN_ISSUES_QUERY = """
query($id: String!, $after: String) {
  project(id: $id) {
    issues(first: 100, after: $after, filter: {state: {type: {nin: ["completed", "canceled"]}}}) {
      pageInfo { hasNextPage endCursor }
      nodes { identifier }
    }
  }
}
"""

_SEARCH_ISSUES_QUERY = """
query SearchIssues($term: String!, $first: Int!, $filter: IssueFilter) {
  searchIssues(term: $term, first: $first, filter: $filter) {
    nodes {
      identifier
      title
      url
      state { name }
      assignee { name }
      parent { identifier }
    }
  }
}
"""

_COMMENTS_SINCE_QUERY = """
query CommentsSince($since: DateTimeOrDuration!, $after: String) {
  comments(first: 100, after: $after, filter: { createdAt: { gt: $since } }) {
    pageInfo { hasNextPage endCursor }
    nodes { id body createdAt issue { identifier } }
  }
}
"""

_ISSUE_CHAIN_QUERY = """
query GetIssueChain($identifier: String!) {
  issue(id: $identifier) {
    identifier
    parent { identifier }
    project { id name }
  }
}
"""

_ISSUE_RELATIONS_QUERY = """
query GetIssueRelations($identifier: String!) {
  issue(id: $identifier) {
    children(first: 100) {
      pageInfo { hasNextPage }
      nodes { identifier state { type } }
    }
    attachments(first: 50) {
      pageInfo { hasNextPage }
      nodes { url }
    }
  }
}
"""

_ISSUE_TEAM_STATE_QUERY = """
query GetIssueTeamState($identifier: String!, $name: String!) {
  issue(id: $identifier) {
    team { states(filter: { name: { eq: $name } }) { nodes { id type } } }
  }
}
"""

_VIEWER_QUERY = """
query GetViewer {
  viewer { id }
}
"""

_ISSUE_BY_IDENTIFIER_QUERY = """
query GetIssueByIdentifier($identifier: String!) {
  issue(id: $identifier) { id }
}
"""

_ISSUE_CREATE_MUTATION = """
mutation CreateIssue($teamId: String!, $title: String!, $description: String!, $parentId: String, $stateId: String, $assigneeId: String, $labelIds: [String!]) {
  issueCreate(input: {
    teamId: $teamId,
    title: $title,
    description: $description,
    parentId: $parentId,
    stateId: $stateId,
    assigneeId: $assigneeId,
    labelIds: $labelIds,
    projectId: null
  }) {
    issue { identifier url }
  }
}
"""

_DRAFT_ISSUE_FIELDS = "id identifier url title description createdAt updatedAt"
_DRAFT_CREATE_MUTATION = f"""
mutation CreateDraftIssue($input: IssueCreateInput!) {{
  issueCreate(input: $input) {{ success issue {{ {_DRAFT_ISSUE_FIELDS} }} }}
}}
"""
_DRAFT_READ_QUERY = f"""
query ReadDraftIssue($id: String!) {{
  issue(id: $id) {{ {_DRAFT_ISSUE_FIELDS} }}
}}
"""
_DRAFT_WRITE_MUTATION = """
mutation WriteDraftDescription($id: String!, $description: String!) {
  issueUpdate(id: $id, input: { description: $description }) { success }
}
"""


_PILLAR_OWNERS_RELPATH = Path(
    "omnibase_internal/src/omnibase_internal/pillar_owners.yaml"
)


def _pillar_owners_path() -> Path:
    """Locate the shared pillar owner map (OMN-17427), failing fast when unresolvable.

    ``ONEX_PILLAR_OWNERS_PATH`` overrides; otherwise the omnibase_internal clone that sits in the
    parent of ``$OMNI_HOME`` (``OMNIBASE_INTERNAL_PATH`` overrides that clone). No default.
    """
    override = os.environ.get("ONEX_PILLAR_OWNERS_PATH")
    if override:
        return Path(override)
    clone = os.environ.get("OMNIBASE_INTERNAL_PATH")
    if clone:
        return Path(clone) / "src/omnibase_internal/pillar_owners.yaml"
    home = os.environ.get("OMNI_HOME")
    if not home:
        raise RuntimeError(
            "pillar_owners map not locatable: set OMNI_HOME, OMNIBASE_INTERNAL_PATH or "
            "ONEX_PILLAR_OWNERS_PATH"
        )
    return Path(home).parent / _PILLAR_OWNERS_RELPATH


def _pillar_entry(pillar: str, path: Path) -> dict[str, Any]:
    """The pillar's entry in the owner map; a map or pillar that cannot be read raises."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"pillar_owners map unreadable at {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise RuntimeError(f"pillar_owners map at {path} must be a mapping")
    pillars = document.get("pillars")
    entry = pillars.get(pillar) if isinstance(pillars, dict) else None
    owner = entry.get("owner_linear_user_id") if isinstance(entry, dict) else None
    if not isinstance(entry, dict) or not isinstance(owner, str) or not owner.strip():
        raise RuntimeError(f"pillar {pillar!r} has no owner_linear_user_id in {path}")
    return dict(entry)


def _resolve_pillar_owner(pillar: str | None, path: Path) -> str | None:
    """Return the Linear user id for the ticket's pillar, or None for the creator default.

    Operator rulings 2026-09-30 (OMN-17427): dashboard (including its data layer) and onboarding
    tickets go to their pillar's owner; everything else to the creator. The pillar is the explicit
    request field; a ticket with none goes to the creator. Owners are
    Linear user ids from omnibase_internal's ``pillar_owners.yaml``, the file the create-ticket
    skill reads. A pillar that applies and has no declared owner raises.
    """
    if not pillar:
        return None
    return str(_pillar_entry(pillar, path)["owner_linear_user_id"]).strip()


def _refuse_lane_assignment(
    pillar: str | None, path: Path, environ: Mapping[str, str] | None = None
) -> None:
    """Refuse a lane's assignment of a pillar whose map entry says lanes may not assign its owner.

    The pillar map declares ``assignable_by_lanes: false`` for such an owner (OMN-17427). This
    node, run by a lane (a declared lane, a subagent or a headless session), then neither assigns
    that owner nor files the ticket for them; the operator or the owner files it. New tickets
    carry no project, so there is no project of the owner's to file into
    (``ModelCreateTicketRequest.project`` is refused).
    """
    if not pillar:
        return
    entry = _pillar_entry(pillar, path)
    if entry.get("assignable_by_lanes") is not False:
        return
    caller = lane_caller(environ)
    if caller:
        raise RuntimeError(
            f"pillar {pillar!r} is refused for a lane ({caller}): lanes may not create tickets "
            "for that pillar's owner or assign them work. Leave --pillar off to file the ticket "
            "under the creator and name the owner's area in the description (OMN-17427)."
        )


# ---------------------------------------------------------------------------
# The installed omniclaude ticket-creation guard (OMN-17942), as a subprocess
# ---------------------------------------------------------------------------

_GUARD_TIMEOUT_S = 60


class TicketGuardRefusedError(RuntimeError):
    """The ticket-creation guard refused the create, or could not decide.

    ``finding_codes`` are the guard's own finding codes (``project_set``,
    ``missing_gate_line``, ...), in the order the guard reported them.
    """

    def __init__(self, message: str, finding_codes: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.finding_codes = list(finding_codes)


class ModelTicketGuardDecision(BaseModel):
    """One decision of the ticket-creation guard."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admitted: bool
    reason: str = ""
    guard_path: str = ""
    finding_codes: list[str] = Field(
        default_factory=list,
        description="The guard's own finding codes, as it reported them on a refusal.",
    )


# The guard prints one "  * [<code>] <field>: ..." line per finding in its reason.
_FINDING_CODE_RE = re.compile(r"^\s*\*\s+\[([a-z][a-z0-9_]*)\]", re.MULTILINE)


def guard_finding_codes(reason: str) -> list[str]:
    """The finding codes the guard named in a refusal ``reason``, in order."""
    return _FINDING_CODE_RE.findall(reason)


@runtime_checkable
class TicketGuardProtocol(Protocol):
    """Decides whether a Linear create payload may be filed."""

    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision: ...


class InstalledPluginTicketGuard:
    """Runs the omniclaude guard's own decision on a ``save_issue`` payload.

    Exit 0 admits, exit 3 refuses with the reason as JSON on stdout, and any
    other exit means the guard could not decide, which is a refusal (the hook's
    own convention).
    """

    def __init__(self, guard_path: Path, lane: str = "") -> None:
        self.guard_path = guard_path
        self.interpreter = sys.executable
        self.lane = lane

    def check(self, tool_input: dict[str, object]) -> ModelTicketGuardDecision:
        payload = json.dumps(
            {"tool_name": "mcp__linear-server__save_issue", "tool_input": tool_input}
        )
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        if self.lane:
            env["ONEX_LANE"] = self.lane
        # --node: this caller is a node, so the guard judges the create as a lane
        # create whatever the environment says (OMN-17942).
        flags = ["--node"]
        done = subprocess.run(
            [self.interpreter, str(self.guard_path), *flags],
            input=payload,
            capture_output=True,
            text=True,
            timeout=_GUARD_TIMEOUT_S,
            env=env,
            check=False,
        )
        path = str(self.guard_path)
        if done.returncode == 0:
            return ModelTicketGuardDecision(admitted=True, guard_path=path)
        if done.returncode == 3:
            try:
                reason = str(json.loads(done.stdout).get("reason", done.stdout))
            except (ValueError, AttributeError):
                reason = done.stdout
            return ModelTicketGuardDecision(
                admitted=False,
                reason=reason,
                guard_path=path,
                finding_codes=guard_finding_codes(reason),
            )
        return ModelTicketGuardDecision(
            admitted=False,
            reason=(
                f"the ticket-creation guard could not decide (exit {done.returncode}): "
                f"{done.stderr.strip()[-2000:]}"
            ),
            guard_path=path,
        )


# ---------------------------------------------------------------------------
# Read and comment: the omnibase_infra Linear project-tracker adapter
# ---------------------------------------------------------------------------


class TicketTrackerProtocol(Protocol):
    """The slice of ``ProtocolProjectTracker`` the read and comment operations use."""

    async def get_issue(self, issue_id: str) -> Any: ...

    async def add_comment(self, issue_id: str, body: str) -> Any: ...

    async def update_issue(self, issue_id: str, updates: dict[str, str]) -> Any: ...

    async def close(self, timeout_seconds: float = 30.0) -> None: ...


@runtime_checkable
class OpenIssueListerProtocol(Protocol):
    """Lists a project's open ticket identifiers (list_open)."""

    def open_issue_ids(self, project_id: str) -> list[str]: ...


class TicketChainReaderProtocol(Protocol):
    """Reads a ticket's parent and project (OMN-28009)."""

    def read_chain(self, ticket_id: str) -> tuple[str, str, str]:
        """``(parent identifier, project id, project name)``, each empty when none."""
        ...


class TicketSearcherProtocol(Protocol):
    """Searches tickets by text with optional filters."""

    def search_issues(
        self,
        query: str,
        *,
        team: str,
        state: str,
        parent: str,
        assignee: str,
        limit: int,
    ) -> list[ModelTicketSearchEntry]: ...


def search_filter(
    *, team: str, state: str, parent: str, assignee: str
) -> dict[str, object]:
    """The Linear issue filter for a search: the team always, the others when given."""
    out: dict[str, object] = {"team": {"name": {"eq": team}}}
    if state.strip():
        out["state"] = {"name": {"eqIgnoreCase": state.strip()}}
    if parent.strip():
        key, _, number = parent.strip().rpartition("-")
        out["parent"] = {
            "team": {"key": {"eq": key}},
            "number": {"eq": int(number)},
        }
    if assignee.strip():
        needle = assignee.strip()
        out["assignee"] = {
            "or": [
                {"name": {"containsIgnoreCase": needle}},
                {"displayName": {"containsIgnoreCase": needle}},
            ]
        }
    return out


class TicketCommentListerProtocol(Protocol):
    """Lists the comments created after an instant."""

    def comments_since(self, since: str) -> tuple[list[ModelTicketCommentEntry], bool]:
        """Return the comments and whether every page was read."""


class TicketHistoryReaderProtocol(Protocol):
    """Reads one ticket's state transitions, oldest first."""

    def read_state_history(
        self, ticket_id: str
    ) -> list[ModelTicketStateTransition]: ...


@runtime_checkable
class TicketRelationsReaderProtocol(Protocol):
    def read_relations(
        self, ticket_id: str
    ) -> tuple[list[ModelTicketChild], list[str]]: ...


class TicketStateResolverProtocol(Protocol):
    """Resolves a workflow state name to its Linear id for one ticket's team."""

    def resolve_state_id(self, ticket_id: str, state: str) -> str: ...


@runtime_checkable
class TicketStateTypeResolverProtocol(Protocol):
    """A resolver that can also say which type a named state is (OMN-28270)."""

    def resolve_state_type(self, ticket_id: str, state: str) -> str: ...


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _added_lines(before: str, after: str) -> list[str]:
    """The lines of ``after`` that ``before`` lacks, in order (an append adds only lines)."""
    remaining = before.split("\n")
    added: list[str] = []
    for line in after.split("\n"):
        if line in remaining:
            remaining.remove(line)
        else:
            added.append(line)
    return added


# The one rule for the answers of a guarded Done (OMN-28608): an answer is used only
# when it is whole and is the one that was asked for. An operation with no rule here is
# refused, so a query added later is refused until it has one.
_ANSWER_OPERATION = re.compile(r"\b(?:query|mutation)\s+(\w+)")


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _text_or_null(record: Mapping[str, object], key: str) -> bool:
    return key in record and (record[key] is None or isinstance(record[key], str))


def _asked_issue(issue: object, issue_id: str) -> dict[str, Any] | None:
    return issue if isinstance(issue, dict) and issue.get("id") == issue_id else None


def _named_issue(issue: object, issue_id: str, ticket_id: str) -> dict[str, Any] | None:
    found = _asked_issue(issue, issue_id)
    if found is None:
        return None
    identifier = found.get("identifier")
    if not isinstance(identifier, str) or identifier.casefold() != ticket_id.casefold():
        return None
    return found


def _judged_issue(data: Mapping[str, Any], issue_id: str, ticket_id: str) -> bool:
    """The issue of a read that is judged: who reads, its state id and its assignee."""
    viewer = data.get("viewer")
    issue = _named_issue(data.get("issue"), issue_id, ticket_id)
    if issue is None or not isinstance(viewer, dict) or not _text(viewer.get("id")):
        return False
    state = issue.get("state")
    if not isinstance(state, dict) or not _text(state.get("id")):
        return False
    if "assignee" not in issue:
        return False
    owner = issue["assignee"]
    return owner is None or (isinstance(owner, dict) and _text(owner.get("id")))


def _first_read(
    data: Mapping[str, Any], _asked: object, issue_id: str, ticket_id: str
) -> bool:
    return _judged_issue(data, issue_id, ticket_id) and _text_or_null(
        data["issue"], "description"
    )


def _last_read(
    data: Mapping[str, Any], _asked: object, issue_id: str, ticket_id: str
) -> bool:
    return _judged_issue(data, issue_id, ticket_id)


def _gate_read(
    data: Mapping[str, Any], _asked: object, issue_id: str, ticket_id: str
) -> bool:
    issue = _named_issue(data.get("issue"), issue_id, ticket_id)
    return (
        issue is not None
        and isinstance(issue.get("title"), str)
        and _text_or_null(issue, "description")
    )


def _issue_list(
    data: Mapping[str, Any], _asked: object, issue_id: str, _ticket_id: str
) -> bool:
    return _asked_issue(data.get("issue"), issue_id) is not None


def _workflow_state(
    data: Mapping[str, Any], asked: object, _issue_id: str, _ticket_id: str
) -> bool:
    state = data.get("workflowState")
    return (
        isinstance(state, dict)
        and state.get("id") == asked
        and _text(state.get("name"))
        and _text(state.get("type"))
    )


def _move(
    data: Mapping[str, Any], _asked: object, issue_id: str, ticket_id: str
) -> bool:
    update = data.get("issueUpdate")
    if not isinstance(update, dict) or update.get("success") is not True:
        return False
    issue = _named_issue(update.get("issue"), issue_id, ticket_id)
    state = None if issue is None else issue.get("state")
    if not isinstance(state, dict):
        return False
    name = state.get("name")
    return (
        isinstance(name, str)
        and name.casefold() == "done"
        and state.get("type") == "completed"
    )


_ANSWER_RULES: dict[str, Callable[[Mapping[str, Any], object, str, str], bool]] = {
    "GetTicketSnapshot": _first_read,
    "GetGuardedTargetState": _issue_list,
    "GetGuardedStateHistory": _issue_list,
    "GetWorkflowState": _workflow_state,
    "GetIssue": _gate_read,
    "GetGuardedLastRead": _last_read,
    "UpdateIssue": _move,
}


def checked_data(
    query: str,
    variables: Mapping[str, object],
    body: str | None,
    *,
    issue_id: str,
    ticket_id: str,
) -> dict[str, Any] | None:
    """The ``data`` of an answer that is whole and is the one asked for, else None."""
    found = _ANSWER_OPERATION.search(query)
    rule = _ANSWER_RULES.get(found.group(1)) if found else None
    if rule is None:
        return None
    try:
        answer = json.loads(body or "")
    except ValueError:
        return None
    if not isinstance(answer, dict) or answer.get("errors"):
        return None
    data = answer.get("data")
    if not isinstance(data, dict):
        return None
    return data if rule(data, variables.get("id"), issue_id, ticket_id) else None


class _WriteNotSentError(RuntimeError):
    """A guarded Done stopped before its mutation left; the message is the refusal."""


def _done_target(issue: dict[str, Any]) -> tuple[str, str]:
    """``(target state id, "")`` or ``("", refusal)``, from the team states of an answer."""
    try:
        states = issue["team"]["states"]
        if states["pageInfo"]["hasNextPage"] is not False:
            return "", "done_target_unread"
        nodes = list(states["nodes"])
        if len(nodes) != 1:
            return "", "done_target_refused"
        node = nodes[0]
        if node["type"] != "completed" or node["name"].casefold() != "done":
            return "", "done_target_refused"
        if not isinstance(node["id"], str) or not node["id"].strip():
            return "", "done_target_unread"
        return node["id"], ""
    except (KeyError, TypeError, AttributeError):
        return "", "done_target_unread"


class _JudgedDoneTracker(AdapterLinearGraphQLProjectTracker):
    """The adapter that writes a guarded Done, with every answer checked (OMN-28608).

    Its update reads and runs the receipt gate by itself. Each answer passes the one rule
    of ``checked_data`` before the adapter sees it, and the mutation leaves only after
    ``last_read`` returns no refusal, with no wait between.
    """

    def __init__(
        self,
        *,
        api_key: str,
        issue_id: str,
        ticket_id: str,
        read_body: Callable[[Any, bool], str | None],
        last_read: Callable[[_JudgedDoneTracker], Awaitable[str]],
        done_write_guard: DoneWriteReceiptGuard | None = None,
    ) -> None:
        super().__init__(api_key, done_write_guard=done_write_guard)
        self._issue_id = issue_id
        self._ticket_id = ticket_id
        self._read_body = read_body
        self._last_read = last_read
        self.refusal = ""
        self.sent = False
        self.move_shown = False

    def _checked(
        self, query: str, variables: dict[str, object], response: Any, *, written: bool
    ) -> dict[str, Any] | None:
        return checked_data(
            query,
            variables,
            self._read_body(response, written),
            issue_id=self._issue_id,
            ticket_id=self._ticket_id,
        )

    async def post_graphql(
        self, query: str, variables: dict[str, object] | None = None
    ) -> Any:
        asked = variables or {}
        if query.lstrip().startswith("mutation"):
            refusal = await self._last_read(self)
            if refusal:
                self.refusal = refusal
                raise _WriteNotSentError(refusal)
            self.sent = True
            response = await super().post_graphql(query, variables)
            self.move_shown = (
                self._checked(query, asked, response, written=True) is not None
            )
            return response
        response = await super().post_graphql(query, variables)
        data = self._checked(query, asked, response, written=False)
        state = None if data is None else data.get("workflowState")
        if data is None:
            self.refusal = (
                "done_target_unread"
                if "GetWorkflowState" in query
                else "done_expected_unread"
            )
        elif state is not None and (
            state["name"].casefold() != "done" or state["type"] != "completed"
        ):
            # Anything else would let the adapter pass the receipt gate by.
            self.refusal = "done_target_refused"
        if self.refusal:
            raise _WriteNotSentError(self.refusal)
        return response

    async def read_checked(
        self, query: str, variables: dict[str, object]
    ) -> dict[str, Any] | None:
        """One request the writer asks itself, under the same rule."""
        response = await super().post_graphql(query, variables)
        return self._checked(query, variables, response, written=False)


def _run_coroutine[T](factory: Callable[[], Awaitable[T]]) -> T:
    """Run a coroutine from this sync handler, whether or not a loop is running."""

    async def _main() -> T:
        return await factory()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_main())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _main()).result()


def _detect_seam(title: str, description: str) -> tuple[bool, list[str]]:
    """Detect seam signals and return (is_seam, interfaces_touched)."""
    text = (title + " " + description).lower()
    interfaces: list[str] = []
    if any(kw in text for kw in _SEAM_TOPICS):
        interfaces.append("topics")
    if any(kw in text for kw in _SEAM_API):
        interfaces.append("public_api")
    if any(kw in text for kw in _SEAM_DB):
        interfaces.append("database")
    if any(kw in text for kw in _SEAM_INFRA):
        interfaces.append("infrastructure")
    return bool(interfaces), interfaces


# ---------------------------------------------------------------------------
# Injectable protocol for Linear (enables unit testing without network calls)
# ---------------------------------------------------------------------------


@runtime_checkable
class LinearTicketClientProtocol(Protocol):
    """Adapter boundary for Linear ticket creation.

    Both the real HTTP client and the unit-test mock implement this interface.
    """

    def create_ticket(
        self,
        *,
        title: str,
        description: str,
        team: str,
        parent: str | None,
        assignee_id: str | None,
        label_names: Sequence[str] = (),
    ) -> tuple[str, str]:
        """Create a Linear issue and return ``(ticket_id, ticket_url)``.

        ``label_names`` are applied at creation (the lane-intake label).

        ``assignee_id`` is a Linear user id; ``None`` assigns the API key's own user (the creator).
        """
        ...


# ---------------------------------------------------------------------------
# Real Linear HTTP gateway (GraphQL)
# ---------------------------------------------------------------------------


_RATE_LIMITED = "rate_limited"

_WRITE_OPERATIONS = frozenset(
    {
        EnumTicketOperation.CREATE,
        EnumTicketOperation.COMMENT,
        EnumTicketOperation.TRANSITION,
        EnumTicketOperation.APPEND_CRITERIA,
        EnumTicketOperation.REPLACE_CRITERION,
        EnumTicketOperation.REMOVE_CRITERION,
        EnumTicketOperation.CLEAR_PROJECT,
        EnumTicketOperation.REPAIR_PROJECT,
    }
)


@dataclass
class _BatchStop:
    """Set by a read_batch's first rate-limit answer: it sends nothing more."""

    hit: bool = False


# A Linear error extensions code: short, upper case, digits and underscores.
_GRAPHQL_CODE_RE = re.compile(r"[A-Z0-9_]{1,64}")


class _LinearGraphQLError(RuntimeError):
    """Linear responded with GraphQL errors.

    ``errors`` keeps the error entries of the response's ``errors`` list, so
    ``graphql_codes`` can name their machine-readable extensions codes. Only
    the codes are safe to log or put on a terminal; the raw error text is not.
    """

    def __init__(self, errors: object) -> None:
        super().__init__(f"Linear GraphQL error: {errors}")
        self.errors: list[dict[str, Any]] = (
            [entry for entry in errors if isinstance(entry, dict)]
            if isinstance(errors, list)
            else []
        )

    @property
    def graphql_codes(self) -> list[str]:
        """The extensions codes of the error entries, deduplicated, in order."""
        codes: list[str] = []
        for entry in self.errors:
            extensions = entry.get("extensions")
            code = extensions.get("code") if isinstance(extensions, dict) else None
            if (
                isinstance(code, str)
                and _GRAPHQL_CODE_RE.fullmatch(code)
                and code not in codes
            ):
                codes.append(code)
        return codes


class LinearTicketHttpGateway:
    """Real Linear GraphQL gateway used by ``HandlerCreateTicket``.

    Reads the API key from the caller-supplied resolved secret — never from
    ``os.environ`` directly. All network interaction is isolated here,
    following the same embedded pattern as
    ``node_repo_health_repair_effect.LinearRepairHttpClient`` and
    ``node_linear_triage.LinearHttpClient`` (this repo intentionally embeds a
    small transport per Linear-writing node rather than sharing one — see
    ``CLAUDE.md`` "Do not make one node import another node's private handler
    or model package"). Named ``...Gateway`` rather than ``...Client`` to
    stay outside the non-canonical lifecycle-class ratchet (OMN-14350).
    """

    _BASE = _LINEAR_GRAPHQL_URL

    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise RuntimeError(
                "LINEAR_API_KEY must not be empty. Resolve it from the "
                "contract api_key_ref before constructing the client."
            )
        self._api_key = api_key

    def _post(self, query: str, variables: dict[str, object]) -> Any:
        import json
        import urllib.request

        payload = json.dumps({"query": query, "variables": variables}).encode()
        req = urllib.request.Request(
            self._BASE,
            data=payload,
            headers={
                "Content-Type": "application/json",
                # No "Bearer" prefix — matches the established Linear auth
                # convention across this repo (see LinearRepairHttpClient).
                "Authorization": self._api_key,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        if data.get("errors"):
            raise _LinearGraphQLError(data["errors"])
        return data

    def read_document(self, query: str, variables: dict[str, object]) -> Any:
        """One query answered whole; an error list beside data raises (OMN-28668)."""
        return self._post(query, variables)

    def viewer_id(self) -> str:
        """The Linear user id this credential writes as (OMN-20355)."""
        viewer = self._post(_VIEWER_QUERY, {}).get("data", {}).get("viewer", {})
        return str(viewer.get("id", ""))

    def create_ticket(
        self,
        *,
        title: str,
        description: str,
        team: str,
        parent: str | None,
        assignee_id: str | None,
        label_names: Sequence[str] = (),
    ) -> tuple[str, str]:
        """Create a new Linear issue and return ``(identifier, url)``."""
        variables = self._create_variables(
            title=title,
            description=description,
            team=team,
            parent=parent,
            assignee_id=assignee_id,
            label_names=label_names,
        )
        result = self._post(_ISSUE_CREATE_MUTATION, variables)
        issue = result.get("data", {}).get("issueCreate", {}).get("issue", {})
        identifier = str(issue.get("identifier", ""))
        url = str(issue.get("url", ""))
        if identifier:
            clear_inherited_project(self.project_gateway(), identifier)
        return identifier, url

    def create_draft_issue(
        self,
        *,
        issue_id: UUID,
        title: str,
        description: str,
        team: str,
        parent: str,
        assignee_id: str | None,
        label_names: Sequence[str],
    ) -> ModelLinearDraftIssue:
        variables = self._create_variables(
            title=title,
            description=description,
            team=team,
            parent=parent,
            assignee_id=assignee_id,
            label_names=label_names,
        )
        try:
            response = self._post(
                _DRAFT_CREATE_MUTATION,
                {"input": {**variables, "id": str(issue_id), "projectId": None}},
            )
            created = (response.get("data") or {}).get("issueCreate") or {}
            if response.get("errors") or created.get("success") is not True:
                raise DraftIssueCreateRefusedError("Linear refused the draft create")
            return ModelLinearDraftIssue.model_validate(created.get("issue"))
        except (_LinearGraphQLError, OSError, ValueError) as exc:
            raise DraftIssueCreateRefusedError(
                "Linear did not confirm the draft create"
            ) from exc

    def read_draft_issue(self, issue_id: UUID) -> ModelLinearDraftIssue | None:
        try:
            response = self._post(_DRAFT_READ_QUERY, {"id": str(issue_id)})
        except _LinearGraphQLError as exc:
            # Linear answers a lookup of an unknown id with exactly this one
            # error beside null data; any other error shape is a real failure.
            if len(exc.errors) == 1 and (
                exc.errors[0].get("message") == "Entity not found: Issue"
            ):
                return None
            raise
        issue = response["data"]["issue"]
        return None if issue is None else ModelLinearDraftIssue.model_validate(issue)

    def write_draft_description(self, issue_id: UUID, description: str) -> None:
        response = self._post(
            _DRAFT_WRITE_MUTATION, {"id": str(issue_id), "description": description}
        )
        updated = (response.get("data") or {}).get("issueUpdate") or {}
        if response.get("errors") or updated.get("success") is not True:
            raise RuntimeError("Linear did not confirm the draft description write")

    def _create_variables(
        self,
        *,
        title: str,
        description: str,
        team: str,
        parent: str | None,
        assignee_id: str | None,
        label_names: Sequence[str],
    ) -> dict[str, object]:
        team_data = self._post(_TEAM_QUERY, {"name": team})
        team_nodes = team_data.get("data", {}).get("teams", {}).get("nodes", [])
        if not team_nodes:
            raise RuntimeError(f"Linear team {team!r} not found")
        team_id = team_nodes[0]["id"]

        # Operator ruling 2026-09-30T14:30:05Z (OMN-17427): every new ticket is
        # created in the Backlog with NO project. The state is set explicitly
        # rather than trusting the team default, and the mutation sends an explicit null projectId.
        state_data = self._post(_BACKLOG_STATE_QUERY, {"teamId": team_id})
        state_nodes = (
            state_data.get("data", {}).get("workflowStates", {}).get("nodes", [])
        )
        if not state_nodes:
            raise RuntimeError(
                f"Linear team {team!r} has no 'Backlog' workflow state; refusing "
                "to create a ticket outside the Backlog (operator ruling "
                "2026-09-30T14:30:05Z, OMN-17427)"
            )

        variables: dict[str, object] = {
            "teamId": team_id,
            "title": title,
            "description": description,
            "stateId": state_nodes[0]["id"],
        }
        if not assignee_id:
            viewer = self._post(_VIEWER_QUERY, {}).get("data", {}).get("viewer", {})
            assignee_id = str(viewer.get("id", ""))
            if not assignee_id:
                raise RuntimeError(
                    "Linear viewer id unavailable; cannot assign the creator"
                )
        variables["assigneeId"] = assignee_id
        if label_names:
            variables["labelIds"] = [
                resolve_label_id(self._post, name, team_id) for name in label_names
            ]
        if parent:
            parent_data = self._post(_ISSUE_BY_IDENTIFIER_QUERY, {"identifier": parent})
            parent_uuid = parent_data.get("data", {}).get("issue", {}).get("id", "")
            if parent_uuid:
                variables["parentId"] = parent_uuid

        return variables

    def project_gateway(self) -> LinearTicketProjectGateway:
        """The project gateway over this client's own GraphQL transport."""
        return LinearTicketProjectGateway(self._post)

    def open_issue_ids(self, project_id: str) -> list[str]:
        """Identifiers of the project's tickets whose state is not completed or canceled, every page."""
        out: list[str] = []
        after: str | None = None
        while True:
            data = self._post(
                _PROJECT_OPEN_ISSUES_QUERY, {"id": project_id, "after": after}
            )
            issues = (data.get("data", {}).get("project") or {}).get("issues") or {}
            out += [str(n["identifier"]) for n in issues.get("nodes", [])]
            page = issues.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                return sorted(out)
            after = str(page["endCursor"])

    def search_issues(
        self,
        query: str,
        *,
        team: str,
        state: str,
        parent: str,
        assignee: str,
        limit: int,
    ) -> list[ModelTicketSearchEntry]:
        """Tickets matching ``query`` in ``team``, any state unless ``state`` is given."""
        data = self._post(
            _SEARCH_ISSUES_QUERY,
            {
                "term": query.strip(),
                "first": limit,
                "filter": search_filter(
                    team=team, state=state, parent=parent, assignee=assignee
                ),
            },
        )
        nodes = ((data.get("data") or {}).get("searchIssues") or {}).get("nodes") or []
        return [
            ModelTicketSearchEntry(
                ticket_id=str(node["identifier"]),
                title=str(node.get("title") or ""),
                ticket_status=str((node.get("state") or {}).get("name") or ""),
                assignee=str((node.get("assignee") or {}).get("name") or ""),
                parent_id=str((node.get("parent") or {}).get("identifier") or ""),
                ticket_url=str(node.get("url") or ""),
            )
            for node in nodes[:limit]
        ]

    def comments_since(self, since: str) -> tuple[list[ModelTicketCommentEntry], bool]:
        """``(comments created after since, False when pages were left unread)``."""
        found: list[ModelTicketCommentEntry] = []
        after: str | None = None
        for _ in range(comment_page_limit(_CONTRACT_PATH)):
            data = self._post(_COMMENTS_SINCE_QUERY, {"since": since, "after": after})
            # A missing connection is an unread window, never an empty one.
            page = data["data"]["comments"]
            found.extend(
                ModelTicketCommentEntry(
                    comment_id=str(node["id"]),
                    ticket_id=str((node.get("issue") or {}).get("identifier") or ""),
                    first_line=str(node.get("body") or "").split("\n", 1)[0][:300],
                    created_at=str(node["createdAt"]),
                )
                for node in page["nodes"]
            )
            if not page["pageInfo"]["hasNextPage"]:
                return found, True
            after = str(page["pageInfo"]["endCursor"])
        return found, False

    def read_chain(self, ticket_id: str) -> tuple[str, str, str]:
        """``(parent identifier, project id, project name)`` of ``ticket_id``, each empty when none.

        Raises ``LookupError`` for a ticket Linear does not know, so an unknown ticket is never read as one with no parent.
        """
        data = self._post(_ISSUE_CHAIN_QUERY, {"identifier": ticket_id})
        issue = (data.get("data") or {}).get("issue")
        if not isinstance(issue, dict):
            raise LookupError(f"{ticket_id} not found in the project tracker")
        parent = issue.get("parent") or {}
        project = issue.get("project") or {}
        return (
            str(parent.get("identifier") or ""),
            str(project.get("id") or ""),
            str(project.get("name") or ""),
        )

    def read_relations(
        self, ticket_id: str
    ) -> tuple[list[ModelTicketChild], list[str]]:
        """``(children, attachment URLs)``; a truncated or missing page raises (OMN-28270)."""
        data = self._post(_ISSUE_RELATIONS_QUERY, {"identifier": ticket_id})
        issue = (data.get("data") or {}).get("issue") or {}
        pages = [issue.get(name) for name in ("children", "attachments")]
        if any(
            not isinstance(page, dict) or page["pageInfo"]["hasNextPage"]
            for page in pages
        ):
            raise LookupError(f"{ticket_id} children or attachments were not all read")
        children, attachments = cast("list[dict[str, Any]]", pages)
        return (
            [
                ModelTicketChild(
                    ticket_id=node["identifier"], state_type=node["state"]["type"]
                )
                for node in children["nodes"]
            ],
            [str(node["url"]) for node in attachments["nodes"]],
        )

    def read_state_history(self, ticket_id: str) -> list[ModelTicketStateTransition]:
        """Every state transition of ``ticket_id``, oldest first, over all history pages.

        Linear's history also records changes that move no state (both states null); those are
        not transitions. Anything that leaves the list possibly incomplete raises: an unknown
        ticket, a missing page, a cursor that does not advance or a transition with one side.
        """
        transitions: list[ModelTicketStateTransition] = []
        after: str | None = None
        while True:
            data = self._post(
                HISTORY_PAGE_QUERY, {"identifier": ticket_id, "after": after}
            )
            issue = (data.get("data") or {}).get("issue")
            found, after = history_page(
                issue.get("history") if isinstance(issue, dict) else None,
                ticket_id,
                after,
            )
            transitions += found
            if after is None:
                return sorted(transitions, key=lambda t: t.at)

    def resolve_state_id(self, ticket_id: str, state: str) -> str:
        """Return the id of workflow state ``state`` on ``ticket_id``'s own team."""
        return str(self._team_state(ticket_id, state)["id"])

    def resolve_state_type(self, ticket_id: str, state: str) -> str:
        """Return the type (``completed``, ``started``, ...) of that same state."""
        return str(self._team_state(ticket_id, state)["type"])

    def _team_state(self, ticket_id: str, state: str) -> dict[str, Any]:
        data = self._post(
            _ISSUE_TEAM_STATE_QUERY, {"identifier": ticket_id, "name": state}
        )
        issue = data.get("data", {}).get("issue") or {}
        nodes = (issue.get("team") or {}).get("states", {}).get("nodes", [])
        if not nodes:
            raise RuntimeError(
                f"Linear ticket {ticket_id!r} has no workflow state named {state!r}"
            )
        return cast("dict[str, Any]", nodes[0])


def linear_api_key() -> str:
    """The Linear API key, resolved from the contract-declared ref; unresolved raises."""
    # Ref-name sourced from contract (not a bare literal).
    linear_ref = contract_secret_ref(_CONTRACT_PATH, "LINEAR_API_KEY")
    secret = resolve_api_key_loop_safe(linear_ref)
    if secret is None:
        raise SecretResolutionError(
            f"api_key_ref {linear_ref!r} resolved to None — "
            "ensure LINEAR_API_KEY is set in the secret store "
            "(~/.omnibase/.env)."
        )
    return secret.get_secret_value()


def build_project_gateway() -> LinearTicketProjectGateway:
    """The live project gateway over the contract-declared Linear key (OMN-21723)."""
    return LinearTicketHttpGateway(linear_api_key()).project_gateway()


class HandlerCreateTicket:
    """The one ticket handler: create, read, comment and transition (OMN-20595).

    Create validates input, runs the installed ticket-creation guard on the
    caller's exact payload, creates the Linear ticket with the description
    unchanged, and fails closed on an empty ``ticket_id``. Read and comment go
    through the omnibase_infra Linear project-tracker adapter.

    Secret resolution:
        - ``LINEAR_API_KEY`` is resolved from the contract-declared ref via
          ``contract_secret_ref`` + ``resolve_api_key_loop_safe``; ``None``
          raises. There is no stub fallback.
        - ``linear_client``, ``tracker`` and ``ticket_guard`` are injection
          seams for tests; when given, they are used directly.
        - ``done_write_guard`` is the Done-write gate both adapters run; without
          one the adapter builds its own, under the process's limits.
    """

    def __init__(
        self,
        linear_client: LinearTicketClientProtocol | None = None,
        pillar_owners_path: Path | None = None,
        tracker: TicketTrackerProtocol | None = None,
        ticket_guard: TicketGuardProtocol | None = None,
        state_resolver: TicketStateResolverProtocol | None = None,
        project_gateway: TicketProjectGatewayProtocol | None = None,
        lane_intake_policy: ModelLaneIntakePolicy | None = None,
        principal_resolver: Callable[[], str] | None = None,
        *,
        lane_id: str | None = None,
        require_description_stamp: bool = False,
        read_copies: TicketReadCopies | None = None,
        requirement_reporter: Callable[[str], ModelRequirementReport] | None = None,
        done_write_guard: DoneWriteReceiptGuard | None = None,
    ) -> None:
        self._done_write_guard = done_write_guard
        self._injectable_requirement_reporter = requirement_reporter
        self._copies = read_copies or SHARED_TICKET_READ_COPIES
        self._lane_id = lane_id
        self._require_description_stamp = require_description_stamp
        self._injectable_lane_intake_policy = lane_intake_policy
        self._injectable_principal_resolver = principal_resolver
        self._injectable_client = linear_client
        self._pillar_owners_path = pillar_owners_path
        self._injectable_tracker = tracker
        self._injectable_guard = ticket_guard
        self._injectable_state_resolver = state_resolver
        self._injectable_project_gateway = project_gateway

    def _linear_api_key(self) -> str:
        return linear_api_key()

    def _get_client(self) -> LinearTicketClientProtocol:
        if self._injectable_client is not None:
            return self._injectable_client
        return LinearTicketHttpGateway(self._linear_api_key())

    def _get_tracker(self) -> TicketTrackerProtocol:
        if self._injectable_tracker is not None:
            return self._injectable_tracker
        return AdapterLinearGraphQLProjectTracker(
            api_key=self._linear_api_key(), done_write_guard=self._done_write_guard
        )

    def _get_open_lister(self) -> OpenIssueListerProtocol:
        if self._injectable_client is not None and hasattr(
            self._injectable_client, "open_issue_ids"
        ):
            return cast(OpenIssueListerProtocol, self._injectable_client)
        return LinearTicketHttpGateway(self._linear_api_key())

    def _get_searcher(self) -> TicketSearcherProtocol:
        if self._injectable_client is not None and hasattr(
            self._injectable_client, "search_issues"
        ):
            return cast(TicketSearcherProtocol, self._injectable_client)
        return LinearTicketHttpGateway(self._linear_api_key())

    def _get_comment_lister(self) -> TicketCommentListerProtocol:
        if self._injectable_client is not None and hasattr(
            self._injectable_client, "comments_since"
        ):
            return cast(TicketCommentListerProtocol, self._injectable_client)
        return LinearTicketHttpGateway(self._linear_api_key())

    def _get_chain_reader(self) -> TicketChainReaderProtocol:
        if self._injectable_client is not None and hasattr(
            self._injectable_client, "read_chain"
        ):
            return cast(TicketChainReaderProtocol, self._injectable_client)
        if self._injectable_tracker is not None:
            # The caller supplied the read transport and no chain reader: no live Linear call is made behind it.
            raise RuntimeError("no chain reader is injected beside the tracker")
        return LinearTicketHttpGateway(self._linear_api_key())

    def _get_history_reader(self) -> TicketHistoryReaderProtocol:
        if self._injectable_client is not None and hasattr(
            self._injectable_client, "read_state_history"
        ):
            return cast(TicketHistoryReaderProtocol, self._injectable_client)
        if self._injectable_tracker is not None:
            # As for the chain: no live Linear call is made behind an injected read transport.
            raise RuntimeError("no history reader is injected beside the tracker")
        return LinearTicketHttpGateway(self._linear_api_key())

    def _relations_of(
        self, ticket_id: str
    ) -> tuple[list[ModelTicketChild], list[str]] | None:
        """Children and attachment URLs, or None when not read."""
        try:
            if isinstance(self._injectable_client, TicketRelationsReaderProtocol):
                return self._injectable_client.read_relations(ticket_id)
            if self._injectable_tracker is not None:
                return None  # no live call behind an injected read transport
            return LinearTicketHttpGateway(self._linear_api_key()).read_relations(
                ticket_id
            )
        except Exception:
            return None

    def _writer_id(self) -> str:
        """The actor this node's writes carry, or "" when it could not be read."""
        try:
            if self._injectable_principal_resolver is not None:
                return self._injectable_principal_resolver()
            viewer = getattr(self._injectable_client, "viewer_id", None)
            if viewer is None:
                if self._injectable_tracker is not None:
                    return ""
                viewer = LinearTicketHttpGateway(self._linear_api_key()).viewer_id
            return str(viewer())
        except Exception:
            return ""

    def _get_state_resolver(self) -> TicketStateResolverProtocol:
        if self._injectable_state_resolver is not None:
            return self._injectable_state_resolver
        return LinearTicketHttpGateway(self._linear_api_key())

    def _get_project_handler(
        self, request: ModelCreateTicketRequest
    ) -> HandlerTicketProject:
        repair = request.operation is EnumTicketOperation.REPAIR_PROJECT
        return HandlerTicketProject(
            self._injectable_project_gateway,
            self._get_lane_intake_policy().label if repair else "",
        )

    def _get_guard(self, lane: str = "", draft: bool = False) -> TicketGuardProtocol:
        if self._injectable_guard is not None:
            return self._injectable_guard
        # The gate is the omnibase_core validator, run in process (OMN-22850); it needs no
        # installed plugin. ``lane`` is the filing lane's identity ("" declares none).
        from omnimarket.nodes.node_create_ticket.handlers.core_ticket_guard import (
            CoreTicketGuard,
        )

        return CoreTicketGuard(lane, draft=draft)

    def _requirement_report(self, description: str) -> ModelRequirementReport:
        """The closer's reading of *description*; a report that cannot be made never stops a create."""
        try:
            read = self._injectable_requirement_reporter
            if read is None:
                from omnimarket.nodes.node_sprint_closer_effect import (
                    report_requirements,
                )

                read = report_requirements
            return read(description)
        except Exception as exc:
            return ModelRequirementReport(
                status=EnumRequirementReportStatus.READER_UNAVAILABLE,
                unavailable_reason=type(exc).__name__,
            )

    def _get_lane_intake_policy(self) -> ModelLaneIntakePolicy:
        if self._injectable_lane_intake_policy is not None:
            return self._injectable_lane_intake_policy
        from omnimarket.nodes.node_create_ticket.handlers.core_ticket_guard import (
            core_lane_intake_policy,
        )

        return core_lane_intake_policy()

    def _assert_lane_actor(self, surface: str) -> None:
        """Refuse a write whose credential is not the declared lane actor (OMN-20355).

        Silent when ``ONEX_AUTOMATION_ACTOR_ID`` is not configured, and the
        principal is then not resolved. Called after dry_run returns, before the
        first Linear write.
        """
        identity = ModelLaneWriteIdentity.from_env(os.environ)
        if identity is None:
            return
        resolve = self._injectable_principal_resolver or (
            LinearTicketHttpGateway(self._linear_api_key()).viewer_id
        )
        assert_linear_principal_is_actor(identity, surface=surface, principal=resolve())

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        """Process one create, read or comment request.

        Until the time a rate limit named, nothing is sent: a read answers from a kept copy or
        refuses, and every other operation refuses (OMN-27938).
        """
        if request.operation is EnumTicketOperation.READ_BATCH:
            return self._read_batch(request)
        writes = request.operation in _WRITE_OPERATIONS and not request.dry_run
        dry_write = request.operation in _WRITE_OPERATIONS and request.dry_run
        if request.operation is not EnumTicketOperation.READ and not dry_write:
            blocked = self._copies.blocked_until()
            if blocked is not None:
                raise TicketRateLimitedError(blocked)
        if writes:
            self._drop_copies(request)
        try:
            return self._dispatch(request)
        except TicketRateLimitedError:
            raise
        except Exception as exc:
            if is_rate_limit(exc):
                raise self._note_rate_limit(exc) from exc
            raise
        finally:
            if writes:
                self._drop_copies(request)

    def _dispatch(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        if request.operation is EnumTicketOperation.READ:
            return self._read(request)
        if request.operation is EnumTicketOperation.COMMENT:
            return self._comment(request)
        if request.operation is EnumTicketOperation.LIST_OPEN:
            return self._list_open(request)
        if request.operation is EnumTicketOperation.SEARCH:
            return self._search(request)
        if request.operation is EnumTicketOperation.LIST_COMMENTS:
            return self._list_comments(request)
        if request.operation is EnumTicketOperation.TRANSITION:
            return self._transition(request)
        if request.operation is EnumTicketOperation.APPEND_CRITERIA:
            return self._append_criteria(request)
        if request.operation in (
            EnumTicketOperation.REPLACE_CRITERION,
            EnumTicketOperation.REMOVE_CRITERION,
        ):
            return self._edit_criterion(request)
        if request.operation in (
            EnumTicketOperation.CLEAR_PROJECT,
            EnumTicketOperation.REPAIR_PROJECT,
        ):
            return self._project_operation(request)
        if request.operation is EnumTicketOperation.CREATE:
            return self._create(request)
        # Named, never filed: an operation served elsewhere must not create a ticket.
        return ModelCreateTicketResult(
            status="refused",
            ok=False,
            refusal=f"operation_not_served: {request.operation}",
        )

    def document_query(self, query: str, variables: dict[str, object]) -> Any:
        """One read-only tracker query under this node's rate-limit marks (OMN-28668)."""
        blocked = self._copies.blocked_until()
        if blocked is not None:
            raise TicketRateLimitedError(blocked)
        gateway = LinearTicketHttpGateway(self._linear_api_key())
        try:
            return gateway.read_document(query, variables)
        except urllib.error.HTTPError as exc:
            # Linear also names a rate limit in the body of a 400.
            if is_rate_limit(exc) or (exc.code == 400 and b"RATELIMITED" in exc.read()):
                raise self._note_rate_limit(exc) from exc
            raise

    def _drop_copies(self, request: ModelCreateTicketRequest) -> None:
        """A write through the node drops the copy; one naming no ticket drops them all."""
        if request.ticket_id:
            self._copies.drop(request.ticket_id)
        else:
            self._copies.drop_all()

    def _note_rate_limit(self, exc: BaseException) -> TicketRateLimitedError:
        """Block until the time the answer named, and return the typed refusal."""
        retry_at = retry_at_of(exc, self._copies.now())
        if retry_at is not None:
            self._copies.block_until(retry_at)
        return TicketRateLimitedError(retry_at)

    def _project_operation(
        self, request: ModelCreateTicketRequest
    ) -> ModelCreateTicketResult:
        # The dry-run check lives in HandlerTicketProject, which the contract also routes to.
        if not request.dry_run:
            self._assert_lane_actor(request.operation.value)
        return self._get_project_handler(request).handle(request)

    def _read_issue(self, ticket_id: str) -> Any:
        """One read through a client of its own: a client is closed after each call."""
        tracker = self._get_tracker()

        async def _get() -> Any:
            try:
                return await tracker.get_issue(ticket_id)
            finally:
                await tracker.close()

        return _run_coroutine(_get)

    @staticmethod
    def _assignee_refusal(
        request: ModelCreateTicketRequest, issue: Any
    ) -> ModelCreateTicketResult | None:
        """A typed refusal when the ticket is assigned to anyone but the requester."""
        assignee = str(getattr(issue, "assignee", "") or "").strip()
        principal = request.requesting_principal.strip()
        if not assignee or assignee == principal:
            return None
        if assignee.casefold() in admitted_assignees():
            return None
        return ModelCreateTicketResult(
            status="refused",
            operation=request.operation,
            ticket_id=str(request.ticket_id),
            team=request.team,
            ok=False,
            refusal="assigned_to_other_principal",
            finding_codes=["assignee_refusal"],
            description_sha256_before=_sha256(
                str(getattr(issue, "description", "") or "")
            ),
            description_sha256_after=_sha256(
                str(getattr(issue, "description", "") or "")
            ),
        )

    def _transition(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        ticket_id = str(request.ticket_id)
        state = request.state.strip()
        # The guard judges the exact update payload filed: the ticket id and the
        # target state, nothing else.
        decision = self._get_guard(self._lane_id or "").check(
            {"id": ticket_id, "state": state}
        )
        if not decision.admitted:
            raise TicketGuardRefusedError(
                "node_create_ticket: the ticket-creation guard refused this "
                f"transition ({decision.guard_path}):\n{decision.reason}",
                decision.finding_codes,
            )
        if request.dry_run:
            return ModelCreateTicketResult(
                status="dry_run",
                operation=EnumTicketOperation.TRANSITION,
                ticket_id=ticket_id,
                team=request.team,
                ticket_status=state,
                guard_path=decision.guard_path,
                dry_run=True,
                guarded_answer=EnumGuardedAnswer.NOT_WRITTEN
                if request.expected is not None
                else None,
            )
        self._assert_lane_actor("transition")
        if request.expected is not None:
            return self._transition_guarded(
                request, request.expected, decision.guard_path
            )
        before_issue = self._read_issue(ticket_id)
        refusal = self._assignee_refusal(request, before_issue)
        if refusal is not None:
            return refusal
        digest = _sha256(str(getattr(before_issue, "description", "") or ""))
        resolver = self._get_state_resolver()
        state_id = resolver.resolve_state_id(ticket_id, state)
        if isinstance(resolver, TicketStateTypeResolverProtocol):
            done = resolver.resolve_state_type(ticket_id, state) == "completed"
        else:
            done = state.casefold() == "done"

        def moved(new_state: str, url: str) -> ModelCreateTicketResult:
            return ModelCreateTicketResult(
                status="transitioned",
                operation=EnumTicketOperation.TRANSITION,
                ticket_id=ticket_id,
                ticket_url=url,
                team=request.team,
                ticket_status=new_state,
                guard_path=decision.guard_path,
                description_sha256_before=digest,
                description_sha256_after=digest,
            )

        if done:
            unconfirmed = self._write_done(
                request,
                prior=str(getattr(before_issue, "state", "") or ""),
                state_id=state_id,
                resolver=resolver,
            )
            if unconfirmed is None:
                return moved(state, str(getattr(before_issue, "url", "") or ""))
            return ModelCreateTicketResult(
                status="refused",
                operation=EnumTicketOperation.TRANSITION,
                ticket_id=ticket_id,
                team=request.team,
                ok=False,
                refusal=unconfirmed,
                finding_codes=[unconfirmed],
                description_sha256_before=digest,
                description_sha256_after=digest,
            )

        issue = self._move_issue(ticket_id, state_id)
        new_state = str(getattr(issue, "state", "") or "")
        if not new_state:
            raise RuntimeError(
                f"node_create_ticket: Linear reported no state for {ticket_id} after "
                "the update; refusing to report status='transitioned'."
            )
        return moved(new_state, str(getattr(issue, "url", "") or ""))

    def _move_issue(
        self,
        ticket_id: str,
        state_id: str,
        *,
        tracker: TicketTrackerProtocol | None = None,
    ) -> Any:
        tracker = tracker or self._get_tracker()

        async def _move() -> Any:
            try:
                return await tracker.update_issue(ticket_id, {"stateId": state_id})
            finally:
                await tracker.close()

        return _run_coroutine(_move)

    def _state_of(self, ticket_id: str) -> str | None:
        """The ticket's state now, or None when it could not be read."""
        try:
            return str(self._read_issue(ticket_id).state or "") or None
        except Exception:
            return None

    def _guarded_answer_body(
        self,
        query: str,
        variables: dict[str, object],
        *,
        issue_id: str,
        ticket_id: str,
        written: bool,
    ) -> str | None:
        """One fresh tracker answer as its body text, or None when it may not be used.

        It asks past the kept copies and joins no read in flight. A rate limit before the
        write raises, as for any request; after the write it is only an unread answer.
        An answer that does not pass ``checked_data`` is never handed on.
        """
        tracker = self._get_tracker()
        if not isinstance(tracker, ProtocolLinearPoster):
            return None

        async def _send() -> Any:
            try:
                return await tracker.post_graphql(query, variables)
            finally:
                await cast(TicketTrackerProtocol, tracker).close()

        try:
            body = self._body_of(_run_coroutine(_send), written=written)
        except TicketRateLimitedError:
            raise
        except Exception as exc:
            _LOG.warning("guarded done read raised (%s)", type(exc).__name__)
            return None
        data = checked_data(
            query, variables, body, issue_id=issue_id, ticket_id=ticket_id
        )
        return None if data is None else body

    def _body_of(self, response: Any, *, written: bool) -> str | None:
        """The body of one tracker answer, or None when it was not read."""
        status = response.status_code
        body = str(response.text)
        if status == 429 or '"RATELIMITED"' in body:
            limit = self._copies.now()
            retry_at = retry_at_from_headers(response.headers, limit)
            if retry_at is not None:
                self._copies.block_until(retry_at)
            if not written:
                raise TicketRateLimitedError(retry_at)
            return None
        return body if status == 200 else None

    @staticmethod
    def _read_judged_fields(answer: str) -> ModelJudgedTicketSeen:
        """Read the judged fields out of one tracker answer, its body as JSON text.

        Each of issue id (data.issue.id), state id (data.issue.state.id) and assignee id
        (data.issue.assignee.id) is known with its value, null or unread. Only the assignee
        can be null, and only when data.issue.assignee is an explicit JSON null. A field
        that is missing, blank, not text or named by an error of a partial answer is
        unread, never unassigned. A value is empty unless the reading is known.
        """

        def unread() -> ModelFieldSeen:
            return ModelFieldSeen(reading=EnumFieldReading.UNREAD, value="")

        def known(value: str) -> ModelFieldSeen:
            return ModelFieldSeen(reading=EnumFieldReading.KNOWN, value=value)

        def nothing_read() -> ModelJudgedTicketSeen:
            return ModelJudgedTicketSeen(
                issue_id=unread(),
                state_id=unread(),
                assignee_id=unread(),
                updated_at=unread(),
            )

        def is_error_path(error_path: Any, field_path: list[str]) -> bool:
            if not isinstance(error_path, list):
                return False
            if len(error_path) > len(field_path):
                return False
            for index, part in enumerate(error_path):
                if not isinstance(part, str) or part != field_path[index]:
                    return False
            return True

        def blocked(field_path: list[str], error_paths: list[Any]) -> bool:
            return any(
                is_error_path(error_path, field_path) for error_path in error_paths
            )

        def lookup(root: Any, keys: list[str]) -> tuple[bool, Any]:
            current: Any = root
            for key in keys:
                if not isinstance(current, dict) or key not in current:
                    return False, None
                current = current[key]
            return True, current

        try:
            parsed: Any = json.loads(answer)
        except Exception:
            return nothing_read()

        error_paths: list[Any] = []
        if isinstance(parsed, dict):
            errors: Any = parsed.get("errors")
            if isinstance(errors, list):
                for error in errors:
                    if isinstance(error, dict):
                        error_paths.append(error.get("path"))

        issue_present, issue_value = (
            lookup(parsed, ["data", "issue"])
            if isinstance(parsed, dict)
            else (False, None)
        )
        if not issue_present or not isinstance(issue_value, dict):
            return nothing_read()

        issue_id_path: list[str] = ["issue", "id"]
        state_id_path: list[str] = ["issue", "state", "id"]
        assignee_id_path: list[str] = ["issue", "assignee", "id"]

        if blocked(issue_id_path, error_paths):
            issue_id_field = unread()
        else:
            present, value = lookup(issue_value, ["id"])
            if present and isinstance(value, str) and value.strip() != "":
                issue_id_field = known(value)
            else:
                issue_id_field = unread()

        if blocked(state_id_path, error_paths):
            state_id_field = unread()
        else:
            present, value = lookup(issue_value, ["state", "id"])
            if present and isinstance(value, str) and value.strip() != "":
                state_id_field = known(value)
            else:
                state_id_field = unread()

        if blocked(assignee_id_path, error_paths):
            assignee_id_field = unread()
        else:
            assignee_present, assignee_value = lookup(issue_value, ["assignee"])
            if assignee_present and assignee_value is None:
                assignee_id_field = ModelFieldSeen(
                    reading=EnumFieldReading.NULL, value=""
                )
            else:
                present, value = lookup(issue_value, ["assignee", "id"])
                if present and isinstance(value, str) and value.strip() != "":
                    assignee_id_field = known(value)
                else:
                    assignee_id_field = unread()

        if blocked(["issue", "updatedAt"], error_paths):
            updated_at_field = unread()
        else:
            present, value = lookup(issue_value, ["updatedAt"])
            if present and isinstance(value, str) and value.strip() != "":
                updated_at_field = known(value)
            else:
                updated_at_field = unread()

        return ModelJudgedTicketSeen(
            issue_id=issue_id_field,
            state_id=state_id_field,
            assignee_id=assignee_id_field,
            updated_at=updated_at_field,
        )

    @staticmethod
    def _expected_matches(
        expected: ModelExpectedTicket,
        seen: ModelJudgedTicketSeen,
        *,
        timed: bool = True,
    ) -> EnumExpectedMatch:
        """Whether the ticket still shows what it was judged on.

        unread when any reading is unread; else changed when the issue id, the state
        id, the assignee (a null assignee matches only an expected null) or the exact
        text of the time of last change differs; else match. ``timed`` is False for the
        confirmation after the write, which moved that time itself and never asks for it.
        """
        if timed and seen.updated_at.reading is EnumFieldReading.UNREAD:
            return EnumExpectedMatch.UNREAD
        if (
            seen.issue_id.reading is EnumFieldReading.UNREAD
            or seen.state_id.reading is EnumFieldReading.UNREAD
            or seen.assignee_id.reading is EnumFieldReading.UNREAD
        ):
            return EnumExpectedMatch.UNREAD
        if (
            seen.issue_id.reading is not EnumFieldReading.KNOWN
            or seen.issue_id.value != expected.issue_id
        ):
            return EnumExpectedMatch.CHANGED
        if (
            seen.state_id.reading is not EnumFieldReading.KNOWN
            or seen.state_id.value != expected.state_id
        ):
            return EnumExpectedMatch.CHANGED
        if seen.assignee_id.reading is EnumFieldReading.NULL:
            if expected.assignee_id is not None:
                return EnumExpectedMatch.CHANGED
        elif seen.assignee_id.reading is EnumFieldReading.KNOWN:
            if (
                expected.assignee_id is None
                or seen.assignee_id.value != expected.assignee_id
            ):
                return EnumExpectedMatch.CHANGED
        else:
            return EnumExpectedMatch.CHANGED
        if timed and seen.updated_at.value != expected.updated_at:
            return EnumExpectedMatch.CHANGED
        return EnumExpectedMatch.MATCH

    def _judged_read(
        self, ticket_id: str, expected: ModelExpectedTicket, *, written: bool = False
    ) -> tuple[EnumExpectedMatch, dict[str, Any] | None, str]:
        """``(verdict, the issue of a usable answer, the writer's own id)``."""
        body = self._guarded_answer_body(
            SNAPSHOT_QUERY if written else JUDGING_SNAPSHOT_QUERY,
            {"id": ticket_id},
            issue_id=expected.issue_id,
            ticket_id=ticket_id,
            written=written,
        )
        if body is None:
            return EnumExpectedMatch.UNREAD, None, ""
        data = cast("dict[str, Any]", json.loads(body)["data"])
        verdict = self._expected_matches(
            expected, self._read_judged_fields(body), timed=not written
        )
        return verdict, data["issue"], self._writer_of(data)

    def _writer_of(self, data: dict[str, Any]) -> str:
        """Who a checked read says is asking, or the injected principal."""
        if self._injectable_principal_resolver is not None:
            return self._writer_id()
        return str(data["viewer"]["id"])

    def _guarded_target(
        self, ticket_id: str, state: str, issue_id: str
    ) -> tuple[str, str]:
        """``(target state id, "")`` or ``("", refusal)``, from one team-state answer."""
        body = self._guarded_answer_body(
            GUARDED_TARGET_QUERY,
            {"identifier": ticket_id, "name": state},
            issue_id=issue_id,
            ticket_id=ticket_id,
            written=False,
        )
        if body is None:
            return "", "done_target_unread"
        return _done_target(json.loads(body)["data"]["issue"])

    def _guarded_history(
        self, ticket_id: str, issue_id: str, *, written: bool = False
    ) -> list[tuple[datetime, str, str, str]] | None:
        """Every state move as ``(at, from id, to id, actor id)``, or None when not whole."""
        moves: list[tuple[datetime, str, str, str]] = []
        after: str | None = None
        cursors: set[str] = set()
        entries: set[str] = set()
        while True:
            body = self._guarded_answer_body(
                GUARDED_HISTORY_QUERY,
                {"identifier": ticket_id, "after": after},
                issue_id=issue_id,
                ticket_id=ticket_id,
                written=written,
            )
            try:
                history = json.loads(body or "")["data"]["issue"]["history"]
                for node in history["nodes"]:
                    entry = node["id"]
                    if not isinstance(entry, str) or not entry or entry in entries:
                        return None
                    entries.add(entry)
                    before, moved_to = node["fromState"], node["toState"]
                    if before is None and moved_to is None:
                        continue
                    ids = (before["id"], moved_to["id"])
                    if not all(isinstance(i, str) and i.strip() for i in ids):
                        return None
                    at = datetime.fromisoformat(
                        node["createdAt"].replace("Z", "+00:00")
                    )
                    actor = str((node.get("actor") or {}).get("id") or "")
                    moves.append((at, ids[0], ids[1], actor))
                page = history["pageInfo"]
                if page["hasNextPage"] is False:
                    return moves
                cursor = page["endCursor"]
                if page["hasNextPage"] is not True or not isinstance(cursor, str):
                    return None
                if not cursor or cursor in cursors:
                    return None
                cursors.add(cursor)
                after = cursor
            except (KeyError, TypeError, ValueError, AttributeError):
                return None

    def _transition_guarded(
        self,
        request: ModelCreateTicketRequest,
        expected: ModelExpectedTicket,
        guard_path: str,
    ) -> ModelCreateTicketResult:
        """Write a Done only for the issue, state and assignee it was judged on.

        The write is made once and never undone, and no comment is posted.
        """
        ticket_id = str(request.ticket_id)
        state = request.state.strip()
        digest = _sha256("")

        def answer(
            word: EnumGuardedAnswer, refusal: str = "", url: str = ""
        ) -> ModelCreateTicketResult:
            return ModelCreateTicketResult(
                status="refused" if refusal else "transitioned",
                operation=EnumTicketOperation.TRANSITION,
                ticket_id=ticket_id,
                ticket_url=url,
                team=request.team,
                ticket_status="" if refusal else state,
                guard_path=guard_path,
                ok=not refusal,
                refusal=refusal,
                finding_codes=[refusal] if refusal else [],
                description_sha256_before=digest,
                description_sha256_after=digest,
                guarded_answer=word,
            )

        def refuse(refusal: str) -> ModelCreateTicketResult:
            return answer(EnumGuardedAnswer.NOT_WRITTEN, refusal)

        def unjudged(verdict: EnumExpectedMatch) -> str:
            if verdict is EnumExpectedMatch.CHANGED:
                return "done_expected_changed"
            return "done_expected_unread"

        verdict, issue, _ = self._judged_read(ticket_id, expected)
        if verdict is not EnumExpectedMatch.MATCH or issue is None:
            return refuse(unjudged(verdict))
        description = str(issue.get("description") or "")
        digest = _sha256(description)
        owner = str((issue.get("assignee") or {}).get("name") or "").strip()
        refusal = self._assignee_refusal(
            request,
            SimpleNamespace(
                # An assignee whose name cannot be read is refused, never let through.
                assignee=owner or expected.assignee_id or "",
                description=description,
            ),
        )
        if refusal is not None:
            return refuse(refusal.refusal)
        target_id, target_refusal = self._guarded_target(
            ticket_id, state, expected.issue_id
        )
        if target_refusal:
            return refuse(target_refusal)
        if target_id == expected.state_id:
            return refuse("done_already_in_state")
        before = self._guarded_history(ticket_id, expected.issue_id)
        if before is None:
            return refuse("done_history_unread")
        # The write goes only through the tracker that reads again as it sends.
        if self._injectable_tracker is not None:
            return refuse("done_write_not_sent")
        writer = ""

        async def last_read(tracker: _JudgedDoneTracker) -> str:
            nonlocal writer
            try:
                data = await tracker.read_checked(
                    GUARDED_LAST_QUERY, {"id": ticket_id, "name": state}
                )
            except TicketRateLimitedError:
                raise
            except Exception as exc:
                _LOG.warning("guarded done last read raised (%s)", type(exc).__name__)
                return "done_expected_unread"
            if data is None:
                return "done_expected_unread"
            seen = self._read_judged_fields(json.dumps({"data": data}))
            verdict = self._expected_matches(expected, seen)
            if verdict is not EnumExpectedMatch.MATCH:
                return unjudged(verdict)
            found_id, found_refusal = _done_target(data["issue"])
            if found_refusal:
                return found_refusal
            if found_id != target_id:
                return "done_target_refused"
            writer = self._writer_of(data)
            return ""

        tracker = _JudgedDoneTracker(
            api_key=self._linear_api_key(),
            issue_id=expected.issue_id,
            ticket_id=ticket_id,
            read_body=lambda response, written: self._body_of(
                response, written=written
            ),
            last_read=last_read,
            done_write_guard=self._done_write_guard,
        )
        unresolved = answer(EnumGuardedAnswer.UNRESOLVED, "done_unresolved")
        try:
            self._move_issue(expected.issue_id, target_id, tracker=tracker)
            if not tracker.move_shown:
                return unresolved
            moves = before
            for attempt in range(request.readback_attempts):
                if attempt:
                    time.sleep(request.readback_delay_s)
                read = self._guarded_history(ticket_id, expected.issue_id, written=True)
                if read is None:
                    return unresolved
                moves = read
                if Counter(moves) - Counter(before):
                    break
            new = Counter(moves) - Counter(before)
            if Counter(before) - Counter(moves) or sum(new.values()) != 1:
                return unresolved
            (at, from_id, to_id, actor) = next(iter(new))
            newest = all(m[0] < at for m in (Counter(moves) - new).elements())
            if not (
                newest
                and writer
                and actor == writer
                and from_id == expected.state_id
                and to_id == target_id
            ):
                return unresolved
            verdict, issue, _ = self._judged_read(
                ticket_id,
                expected.model_copy(update={"state_id": target_id}),
                written=True,
            )
            if verdict is not EnumExpectedMatch.MATCH or issue is None:
                return unresolved
        except DoneWriteRefusedError:
            raise
        except Exception as exc:
            if not tracker.sent:
                if isinstance(exc, TicketRateLimitedError):
                    raise
                return refuse(tracker.refusal or "done_write_not_sent")
            _LOG.warning("guarded done unresolved (%s)", type(exc).__name__)
            return unresolved
        return answer(EnumGuardedAnswer.READS_DONE, url=str(issue.get("url") or ""))

    def _write_done(
        self,
        request: ModelCreateTicketRequest,
        *,
        prior: str,
        state_id: str,
        resolver: TicketStateResolverProtocol,
    ) -> str | None:
        """Write a Done and read it back; None when confirmed, else what happened (OMN-28270).

        Confirmed means the ticket reads in the requested state and its history carries a
        move into it that the read before the write did not have. An unconfirmed write is
        restored once, and only while the ticket still reads as the write left it, so a
        change made by someone in between stands and no restore can loop. A write whose
        restore target or history could not be read first is not made.
        """
        ticket_id = str(request.ticket_id)
        state = request.state.strip()
        if prior.casefold() == state.casefold():
            return "done_already_in_state"
        before, _ = self._history_of(ticket_id)
        if before is None:
            return "done_history_unread"
        if not prior:
            return "done_prior_state_unread"
        try:
            prior_id = resolver.resolve_state_id(ticket_id, prior)
        except Exception:
            return "done_prior_state_unread"
        try:
            self._move_issue(ticket_id, state_id)
        except DoneWriteRefusedError:
            raise
        except Exception as exc:
            # The outcome is unknown, so the readback decides it. The type name alone.
            _LOG.warning("done write raised (%s)", type(exc).__name__)
        seen = {(t.at, t.to_state) for t in before}
        current: str | None = None
        for attempt in range(request.readback_attempts):
            if attempt:
                time.sleep(request.readback_delay_s)
            current = self._state_of(ticket_id)
            history, _ = self._history_of(ticket_id)
            if (
                current is not None
                and current.casefold() == state.casefold()
                and any(
                    t.to_state.casefold() == state.casefold()
                    and (t.at, t.to_state) not in seen
                    for t in history or []
                )
            ):
                return None
        if current is None:
            return "done_unconfirmed_state_unread"
        if current.casefold() == prior.casefold():
            return "done_unconfirmed_reads_prior_state"
        if current.casefold() != state.casefold():
            return "done_unconfirmed_left_as_changed"
        try:
            self._move_issue(ticket_id, prior_id)
        except Exception as exc:
            _LOG.warning("done restore raised (%s)", type(exc).__name__)
        restored = (self._state_of(ticket_id) or "").casefold() == prior.casefold()
        outcome = (
            "done_unconfirmed_restored"
            if restored
            else "done_unconfirmed_restore_failed"
        )
        try:
            self._post_comment(
                ticket_id,
                f"The move to {state} could not be read back. "
                + (
                    f"The ticket is in {prior} again, its state before the write."
                    if restored
                    else f"Restoring {prior} could not be read back either: check this ticket."
                ),
            )
        except Exception as exc:
            _LOG.warning("done restore comment failed (%s)", type(exc).__name__)
        return outcome

    def _append_criteria(
        self, request: ModelCreateTicketRequest
    ) -> ModelCreateTicketResult:
        """Append one labelled criterion line under the criteria section (OMN-26918).

        Idempotent when label and line are present; refuses a label that exists
        with different text; no existing line is rewritten.
        """
        ticket_id = str(request.ticket_id)
        line = request.criterion_line
        issue = self._read_issue(ticket_id)
        current = str(issue.description or "")
        before = _sha256(current)
        status, updated = insert_criterion(current, request.criterion_label, line)

        def result(
            outcome: str,
            codes: list[str] | None = None,
            after: str | None = None,
            added: list[str] | None = None,
        ) -> ModelCreateTicketResult:
            return ModelCreateTicketResult(
                status=outcome,
                operation=EnumTicketOperation.APPEND_CRITERIA,
                ticket_id=ticket_id,
                team=request.team,
                finding_codes=codes or [],
                ok=outcome != "error",
                description_sha256_before=before,
                description_sha256_after=before if after is None else _sha256(after),
                lines_added=added or [],
                dry_run=request.dry_run,
            )

        if status == "conflict":
            return result("error", ["criterion_label_conflict"])
        refusal = self._assignee_refusal(request, issue)
        if refusal is not None:
            return refusal
        if status == "unchanged":
            return result("criteria_unchanged")
        added = _added_lines(current, updated)
        if request.dry_run:
            return result("dry_run", after=updated, added=added)
        self._assert_lane_actor("append_criteria")
        # The read helper closed its tracker; the write opens its own (OMN-27662).
        write_tracker = self._get_tracker()

        async def _write() -> Any:
            try:
                return await write_tracker.update_issue(
                    ticket_id, {"description": updated}
                )
            finally:
                await write_tracker.close()

        written_issue = _run_coroutine(_write)
        written = str(getattr(written_issue, "description", "") or "")
        if line not in written.split("\n"):
            raise RuntimeError(
                f"node_create_ticket: Linear's readback of {ticket_id} lacks the "
                "appended criterion; refusing to report status='criteria_appended'."
            )
        return result("criteria_appended", after=written, added=added)

    def _edit_criterion(
        self, request: ModelCreateTicketRequest
    ) -> ModelCreateTicketResult:
        """Replace or remove the one criterion line named by its text (OMN-27663)."""
        ticket_id = str(request.ticket_id)
        operation = request.operation
        removing = operation is EnumTicketOperation.REMOVE_CRITERION
        replacement = None if removing else request.replacement_line
        issue = self._read_issue(ticket_id)
        refusal = self._assignee_refusal(request, issue)
        if refusal is not None:
            return refusal
        current = str(issue.description or "")
        before = _sha256(current)
        status, updated = edit_criterion(current, request.criterion_line, replacement)

        def result(
            outcome: str,
            codes: list[str] | None = None,
            after: str | None = None,
            added: list[str] | None = None,
        ) -> ModelCreateTicketResult:
            return ModelCreateTicketResult(
                status=outcome,
                operation=operation,
                ticket_id=ticket_id,
                team=request.team,
                finding_codes=codes or [],
                ok=outcome != "error",
                description_sha256_before=before,
                description_sha256_after=before if after is None else _sha256(after),
                lines_added=added or [],
                dry_run=request.dry_run,
            )

        if status == "missing":
            return result("error", ["criterion_line_not_found"])
        if status == "conflict":
            return result("error", ["criterion_label_conflict"])
        if status == "unchanged":
            return result("criteria_unchanged")
        added = _added_lines(current, updated)
        if request.dry_run:
            return result("dry_run", after=updated, added=added)
        self._assert_lane_actor(operation.value)
        tracker = self._get_tracker()

        async def _write() -> Any:
            try:
                return await tracker.update_issue(ticket_id, {"description": updated})
            finally:
                await tracker.close()

        written = str(getattr(_run_coroutine(_write), "description", "") or "")
        # The named line has one copy fewer, and a replacement one copy more.
        old, new = request.criterion_line, written.split("\n")
        if new.count(old) != current.split("\n").count(old) - 1 or (
            replacement is not None and replacement not in new
        ):
            raise RuntimeError(
                f"node_create_ticket: Linear's readback of {ticket_id} does not show "
                "the criterion edit; refusing to report it done."
            )
        outcome = "criterion_removed" if removing else "criterion_replaced"
        return result(outcome, after=written, added=added)

    def _read(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        ticket_id = str(request.ticket_id)
        max_age_s = self._allowed_age(request)
        hit = (
            None
            if request.judging
            else self._copies.get(ticket_id, max_age_s, full=True)
        )
        if hit is None or hit[0].history_next is not None:
            tracker = self._get_tracker()

            async def _get() -> tuple[ModelTicketSnapshot, float]:
                try:
                    return await self._snapshot(
                        tracker, request, ticket_id, max_age_s, full=True
                    )
                finally:
                    await tracker.close()

            hit = _run_coroutine(_get)
        snapshot, age_s = hit
        asked_age = request.max_age_s > 0
        return ModelCreateTicketResult(
            status="read",
            operation=EnumTicketOperation.READ,
            ticket_id=snapshot.ticket_id,
            ticket_url=snapshot.ticket_url,
            title=snapshot.title,
            team=request.team,
            ticket_status=snapshot.ticket_status,
            assignee=snapshot.assignee,
            assignee_id=snapshot.assignee_id,
            chain_read=snapshot.chain_read,
            parent_id=snapshot.parent_id,
            project_id=snapshot.project_id,
            project_name=snapshot.project_name,
            relations_read=snapshot.children is not None,
            children=snapshot.children,
            attachment_urls=snapshot.attachment_urls,
            writer_id=snapshot.writer_id,
            state_history_read=snapshot.history is not None,
            state_history=snapshot.history,
            state_history_unread_reason=snapshot.history_unread_reason,
            description_body=snapshot.description,
            description_sha256_before=_sha256(snapshot.description),
            description_sha256_after=_sha256(snapshot.description),
            judged=snapshot.judged,
            read_at=snapshot.read_at if asked_age else None,
            age_s=age_s if asked_age else None,
        )

    def _allowed_age(self, request: ModelCreateTicketRequest) -> float:
        """The caller's max_age_s under the store's ceiling; 0 reads live."""
        if request.max_age_s <= 0:
            return 0.0
        return min(request.max_age_s, float(read_copy_max_age_ceiling()))

    async def _snapshot(
        self,
        tracker: TicketTrackerProtocol,
        request: ModelCreateTicketRequest,
        ticket_id: str,
        max_age_s: float,
        *,
        full: bool,
        stop: _BatchStop | None = None,
        chain_reader: TicketChainReaderProtocol | None = None,
        chain_setup_failure: str = "",
    ) -> tuple[ModelTicketSnapshot, float]:
        """``(ticket, age)`` from a young enough copy, a read in flight, or Linear."""
        # Taken before anything is read: a write that lands from here on keeps what
        # this call assembles out of the copies.
        since = self._copies.generation()
        hit = (
            None
            if request.judging
            else self._copies.get(ticket_id, max_age_s, full=full)
        )
        if hit is not None and not (full and hit[0].history_next):
            return hit
        blocked = self._copies.blocked_until()
        if blocked is not None:
            raise TicketRateLimitedError(blocked)
        limit_s = None if full else request.read_timeout_s

        async def _fetch() -> ModelTicketSnapshot:
            try:
                if self._reads_in_one_query(tracker):
                    now = self._copies.now()
                    data = await asyncio.wait_for(
                        post_query(
                            cast(ProtocolLinearPoster, tracker),
                            JUDGING_SNAPSHOT_QUERY
                            if request.judging
                            else SNAPSHOT_QUERY,
                            {"id": ticket_id},
                            now,
                        ),
                        timeout=limit_s,
                    )
                    found = snapshot_from(data, ticket_id, now)
                    if request.judging:
                        found = found.model_copy(
                            update={"judged": self._judged_evidence(data)}
                        )
                    if self._injectable_principal_resolver is None:
                        return found
                    return found.model_copy(update={"writer_id": self._writer_id()})
                return await self._snapshot_from_readers(
                    tracker,
                    request,
                    ticket_id,
                    full=full,
                    stop=stop,
                    chain_reader=chain_reader,
                    chain_setup_failure=chain_setup_failure,
                )
            except TicketRateLimitedError as exc:
                raise self._note_rate_limit(exc) from exc
            except Exception as exc:
                if is_rate_limit(exc):
                    raise self._note_rate_limit(exc) from exc
                raise

        if hit is not None:
            snapshot = hit[0]
        elif request.judging:
            # Its own live read: it joins no flight and is never kept, so ordinary
            # and judging reads never answer each other.
            snapshot = await _fetch()
        else:
            flight, leads = self._copies.begin(ticket_id)
            if leads:
                try:
                    snapshot = await _fetch()
                except Exception as exc:
                    self._copies.finish(ticket_id, flight, error=exc)
                    raise
                except BaseException:
                    self._copies.finish(ticket_id, flight)
                    raise
                # A chain a rate limit cut short is not a copy to keep.
                self._copies.finish(ticket_id, flight, snapshot)
                if snapshot.chain_unread_reason == _RATE_LIMITED:
                    self._copies.drop(ticket_id)
            else:
                snapshot = await asyncio.wait_for(
                    asyncio.wrap_future(flight), timeout=limit_s
                )
                if full and not snapshot.full:
                    snapshot = await _fetch()
        if full and snapshot.history_next is not None:
            snapshot = await self._with_whole_history(tracker, ticket_id, snapshot)
            if not request.judging:
                self._copies.keep(ticket_id, snapshot, since=since)
        age_s = (self._copies.now() - snapshot.read_at).total_seconds()
        return snapshot, max(age_s, 0.0)

    def _judged_evidence(self, data: Mapping[str, Any]) -> ModelExpectedTicket | None:
        """What a Done may be judged on, out of one answer; None when a part is unread."""
        seen = self._read_judged_fields(json.dumps({"data": data}))
        parts = (seen.issue_id, seen.state_id, seen.assignee_id, seen.updated_at)
        if any(part.reading is EnumFieldReading.UNREAD for part in parts):
            return None
        return ModelExpectedTicket(
            issue_id=seen.issue_id.value,
            state_id=seen.state_id.value,
            assignee_id=seen.assignee_id.value
            if seen.assignee_id.reading is EnumFieldReading.KNOWN
            else None,
            updated_at=seen.updated_at.value,
        )

    def _reads_in_one_query(self, tracker: TicketTrackerProtocol) -> bool:
        """True for the live adapter; an injected chain reader keeps the separate reads."""
        return isinstance(tracker, ProtocolLinearPoster) and not hasattr(
            self._injectable_client, "read_chain"
        )

    async def _with_whole_history(
        self,
        tracker: TicketTrackerProtocol,
        ticket_id: str,
        snapshot: ModelTicketSnapshot,
    ) -> ModelTicketSnapshot:
        """The further history pages, one request each."""
        transitions = list(snapshot.history or [])
        after = snapshot.history_next
        try:
            while after is not None:
                data = await post_query(
                    cast(ProtocolLinearPoster, tracker),
                    HISTORY_PAGE_QUERY,
                    {"identifier": snapshot.ticket_id, "after": after},
                    self._copies.now(),
                )
                found, after = history_page(
                    (data.get("issue") or {}).get("history"), ticket_id, after
                )
                transitions += found
        except Exception as exc:
            if is_rate_limit(exc):
                self._note_rate_limit(exc)
            return snapshot.model_copy(
                update={
                    "history": None,
                    "history_next": None,
                    "history_unread_reason": type(exc).__name__,
                    # An unread history answers no later read.
                    "full": False,
                }
            )
        return snapshot.model_copy(
            update={
                "history": sorted(transitions, key=lambda t: t.at),
                "history_next": None,
            }
        )

    async def _snapshot_from_readers(
        self,
        tracker: TicketTrackerProtocol,
        request: ModelCreateTicketRequest,
        ticket_id: str,
        *,
        full: bool,
        stop: _BatchStop | None,
        chain_reader: TicketChainReaderProtocol | None,
        chain_setup_failure: str,
    ) -> ModelTicketSnapshot:
        """The same snapshot over injected readers, which answer one part each."""
        read_at = self._copies.now()
        limit_s = None if full else request.read_timeout_s
        issue = await asyncio.wait_for(tracker.get_issue(ticket_id), timeout=limit_s)
        identifier = ticket_id if not full else str(issue.identifier)
        chain: tuple[str, str, str] | None = None
        chain_failure = ""
        if full:
            chain = self._chain_of(identifier)
        elif chain_reader is None:
            chain_failure = chain_setup_failure
        elif stop is not None and stop.hit:
            chain_failure = _RATE_LIMITED
        else:
            try:
                chain = await asyncio.wait_for(
                    asyncio.to_thread(chain_reader.read_chain, ticket_id),
                    timeout=limit_s,
                )
            except TimeoutError:
                chain_failure = "timeout"
            except Exception as exc:
                if is_rate_limit(exc):
                    self._note_rate_limit(exc)
                    if stop is not None:
                        stop.hit = True
                    chain_failure = _RATE_LIMITED
                else:
                    chain_failure = type(exc).__name__
        history, history_unread = self._history_of(identifier) if full else (None, "")
        relations = self._relations_of(identifier) if full else None
        return ModelTicketSnapshot(
            ticket_id=identifier,
            ticket_url=str(issue.url or ""),
            title=str(issue.title),
            description=str(getattr(issue, "description", "") or ""),
            ticket_status=str(issue.state),
            assignee=str(getattr(issue, "assignee", "") or ""),
            chain_read=chain is not None,
            chain_unread_reason=chain_failure,
            parent_id=chain[0] if chain else "",
            project_id=chain[1] if chain else "",
            project_name=chain[2] if chain else "",
            children=relations[0] if relations else None,
            attachment_urls=relations[1] if relations else None,
            history=history,
            history_unread_reason=history_unread,
            writer_id=self._writer_id() if full else "",
            read_at=read_at,
            full=full,
        )

    def _chain_of(self, ticket_id: str) -> tuple[str, str, str] | None:
        """``(parent, project id, project name)`` of one ticket, or None when they could not be read.

        A read that fails is None and never an empty chain: an empty parent says the ticket has none.
        """
        try:
            return self._get_chain_reader().read_chain(ticket_id)
        except Exception:
            return None

    def _history_of(
        self, ticket_id: str
    ) -> tuple[list[ModelTicketStateTransition] | None, str]:
        """``(transitions, "")``, or ``(None, exception type name)`` when they were not read."""
        try:
            return self._get_history_reader().read_state_history(ticket_id), ""
        except Exception as exc:
            if is_rate_limit(exc):
                self._note_rate_limit(exc)
            # The type name alone: exception text can carry adapter headers.
            return None, type(exc).__name__

    def _read_batch(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        """Read every requested ticket through one client; an unreadable one is marked unread.

        Each ticket's parent and project are read beside its status (OMN-28009); a chain that could not be
        read leaves the ticket read with ``chain_read`` False and the exception's type name.

        The first rate-limit answer ends the batch's Linear calls: a ticket with no young enough copy
        is marked unread with ``rate_limited``, a chain not yet read likewise. At most
        ``read_batch_concurrency`` tickets are read at once, so only those are already in flight then.
        """
        bound = read_batch_concurrency(_CONTRACT_PATH)
        max_age_s = self._allowed_age(request)
        tracker = self._get_tracker()
        ids = list(dict.fromkeys(request.ticket_ids))
        stop = _BatchStop()
        chain_reader: TicketChainReaderProtocol | None = None
        chain_setup_failure = ""
        if not self._reads_in_one_query(tracker):
            try:
                chain_reader = self._get_chain_reader()
            except Exception as exc:
                chain_setup_failure = type(exc).__name__

        def _unread(
            ticket_id: str, reason: str, retry_at: datetime | None = None
        ) -> ModelTicketBatchEntry:
            return ModelTicketBatchEntry(
                ticket_id=ticket_id,
                read=False,
                unread_reason=reason,
                retry_at=retry_at,
            )

        async def _one(ticket_id: str) -> ModelTicketBatchEntry:
            if stop.hit and self._copies.get(ticket_id, max_age_s, full=False) is None:
                return _unread(ticket_id, _RATE_LIMITED, self._copies.blocked_until())
            try:
                snapshot, age_s = await self._snapshot(
                    tracker,
                    request,
                    ticket_id,
                    max_age_s,
                    full=False,
                    stop=stop,
                    chain_reader=chain_reader,
                    chain_setup_failure=chain_setup_failure,
                )
            except TimeoutError:
                return _unread(ticket_id, "timeout")
            except TicketRateLimitedError as exc:
                stop.hit = True
                return _unread(ticket_id, _RATE_LIMITED, exc.retry_at)
            except Exception as exc:
                # The type name alone: exception text can carry adapter headers.
                return _unread(ticket_id, type(exc).__name__)
            asked_age = request.max_age_s > 0
            chain_limited = snapshot.chain_unread_reason == _RATE_LIMITED
            return ModelTicketBatchEntry(
                ticket_id=ticket_id,
                read=True,
                ticket_status=snapshot.ticket_status,
                assignee=snapshot.assignee,
                assignee_id=snapshot.assignee_id,
                title=snapshot.title,
                ticket_url=snapshot.ticket_url,
                chain_read=snapshot.chain_read,
                chain_unread_reason=snapshot.chain_unread_reason,
                parent_id=snapshot.parent_id,
                project_id=snapshot.project_id,
                project_name=snapshot.project_name,
                read_at=snapshot.read_at if asked_age else None,
                age_s=age_s if asked_age else None,
                retry_at=self._copies.blocked_until() if chain_limited else None,
            )

        async def _all() -> list[ModelTicketBatchEntry]:
            slots = asyncio.Semaphore(bound)

            async def _bounded(ticket_id: str) -> ModelTicketBatchEntry:
                async with slots:
                    return await _one(ticket_id)

            try:
                return list(await asyncio.gather(*(_bounded(t) for t in ids)))
            finally:
                await tracker.close()

        return ModelCreateTicketResult(
            status="read_batch",
            operation=EnumTicketOperation.READ_BATCH,
            team=request.team,
            batch=_run_coroutine(_all),
        )

    def _list_open(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        """The identifiers of a project's tickets that are not completed or canceled, sorted."""
        ids = self._get_open_lister().open_issue_ids(request.project.strip())
        return ModelCreateTicketResult(
            status="listed",
            operation=EnumTicketOperation.LIST_OPEN,
            team=request.team,
            candidate_ids=sorted(ids),
        )

    def _search(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        """Tickets whose text matches the query, in the request's team, with the filters applied."""
        matches = self._get_searcher().search_issues(
            request.query,
            team=request.team,
            state=request.state,
            parent=request.parent or "",
            assignee=request.assignee,
            limit=request.limit,
        )
        return ModelCreateTicketResult(
            status="searched",
            operation=EnumTicketOperation.SEARCH,
            team=request.team,
            matches=matches,
        )

    def _list_comments(
        self, request: ModelCreateTicketRequest
    ) -> ModelCreateTicketResult:
        """Every comment created after the request's since (OMN-28386)."""
        assert request.since is not None  # the request model requires it
        comments, complete = self._get_comment_lister().comments_since(
            request.since.isoformat()
        )
        return ModelCreateTicketResult(
            status="listed",
            operation=EnumTicketOperation.LIST_COMMENTS,
            team=request.team,
            comments=comments,
            comments_complete=complete,
        )

    def _post_comment(self, ticket_id: str, body: str) -> Any:
        tracker = self._get_tracker()

        async def _post() -> Any:
            try:
                return await tracker.add_comment(ticket_id, body)
            finally:
                await tracker.close()

        return _run_coroutine(_post)

    def _comment(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        ticket_id = str(request.ticket_id)
        if request.dry_run:
            return ModelCreateTicketResult(
                status="dry_run",
                operation=EnumTicketOperation.COMMENT,
                ticket_id=ticket_id,
                team=request.team,
                dry_run=True,
            )
        self._assert_lane_actor("comment")
        comment = self._post_comment(ticket_id, request.body)
        comment_id = str(getattr(comment, "id", "") or "")
        if not comment_id:
            raise RuntimeError(
                f"node_create_ticket: Linear returned no comment id for {ticket_id}; "
                "refusing to report status='commented'."
            )
        return ModelCreateTicketResult(
            status="commented",
            operation=EnumTicketOperation.COMMENT,
            ticket_id=ticket_id,
            team=request.team,
            comment_id=comment_id,
        )

    def _create(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        errors: list[str] = []

        # Validate parent ID format
        if request.parent and not _PARENT_RE.match(request.parent):
            errors.append(
                f"Invalid parent ID format: {request.parent!r} (expected OMN-XXXX)"
            )

        # Validate blocked_by IDs
        for bid in request.blocked_by:
            if not _PARENT_RE.match(bid):
                errors.append(
                    f"Invalid blocked_by ID format: {bid!r} (expected OMN-XXXX)"
                )

        if errors:
            return ModelCreateTicketResult(
                status="error",
                title=request.title,
                team=request.team,
                validation_errors=errors,
                dry_run=request.dry_run,
            )

        # A lane may not assign a pillar whose owner the map keeps out of lanes' hands (OMN-17427),
        # and the refusal comes before the guard.
        if request.pillar:
            _refuse_lane_assignment(
                request.pillar,
                self._pillar_owners_path or _pillar_owners_path(),
                {"ONEX_LANE": self._lane_id} if self._lane_id is not None else None,
            )

        # The guard judges the final body: the original free text or the
        # rendered draft contract. Drafts also get a preview check before create.
        # Every item this node opens is lane-created (OMN-17942): it carries the
        # lane-intake label and a first-line stamp naming its lane, and the guard
        # refuses a create with no lane identity, label or stamp. No count refuses it.
        lane = self._lane_id if self._lane_id is not None else declared_lane()
        intake = self._get_lane_intake_policy()
        description = (
            stamp_description(request.description, intake, lane)
            if lane
            else request.description
        )
        if (
            self._require_description_stamp
            and description != request.description
            and (request.draft is None or request.description)
        ):
            raise TicketGuardRefusedError(
                "bus create requires the caller first-line lane stamp; description is never rewritten",
                ["lane_stamp_missing"],
            )
        draft_create = (
            DraftTicketCreate(request, description)
            if request.draft is not None
            else None
        )
        preview = draft_create.preview() if draft_create is not None else None
        guarded_body = preview.description_body if preview is not None else description
        parent = draft_create.parent if draft_create is not None else request.parent
        tool_input: dict[str, object] = {
            "team": request.team,
            "title": preview.title if preview is not None else request.title,
            "description": guarded_body,
            "state": "Backlog",
            "labels": [intake.label],
        }
        if parent:
            tool_input["parentId"] = parent
        if request.project.strip():
            # Judged by the guard, which refuses it with its own project_set finding.
            tool_input["project"] = request.project
        guard = self._get_guard(lane, draft=draft_create is not None)

        def guard_description(body: str) -> str:
            decision = guard.check({**tool_input, "description": body})
            if not decision.admitted:
                raise TicketGuardRefusedError(
                    "node_create_ticket: the ticket-creation guard refused this create "
                    f"({decision.guard_path}):\n{decision.reason}",
                    decision.finding_codes,
                )
            return decision.guard_path

        guard_path = guard_description(guarded_body)
        if request.project.strip():
            # A guard that admits a project is not this node's guard (OMN-17427): never file it.
            raise TicketGuardRefusedError(
                f"node_create_ticket: project={request.project!r} refused: every new "
                "ticket is created in the Backlog with no project (operator ruling "
                "2026-09-30T14:30:05Z, OMN-17427).",
                ["project_set"],
            )

        if request.dry_run:
            if preview is not None:
                return preview.model_copy(
                    update={
                        "guard_path": guard_path,
                        "requirement_report": self._requirement_report(
                            preview.description_body
                        ),
                    }
                )
            return ModelCreateTicketResult(
                status="dry_run",
                route="free_text",
                title=request.title,
                team=request.team,
                guard_path=guard_path,
                description_body=description,
                requirement_report=self._requirement_report(description),
                dry_run=True,
            )

        assignee_id = (
            _resolve_pillar_owner(
                request.pillar, self._pillar_owners_path or _pillar_owners_path()
            )
            if request.pillar
            else None
        )
        self._assert_lane_actor("create")
        client = self._get_client()
        if draft_create is not None:
            if not isinstance(client, ProtocolLinearDraftTicketGateway):
                raise RuntimeError(
                    "the Linear gateway does not support typed draft creation"
                )
            created = draft_create.create(
                client,
                assignee_id=assignee_id,
                label_names=[intake.label],
                guard_final=guard_description,
            )
            return created.model_copy(
                update={
                    "requirement_report": self._requirement_report(
                        created.description_body
                    )
                }
            )

        is_seam, interfaces = _detect_seam(request.title, request.description)
        contract_completeness = "full" if is_seam else "stub"
        ticket_id, ticket_url = client.create_ticket(
            title=request.title,
            description=description,
            team=request.team,
            parent=request.parent,
            assignee_id=assignee_id,
            label_names=[intake.label],
        )

        # Fail-closed (OMN-14547): a "created" result with no id is a lie —
        # never emit it. Either Linear genuinely created the ticket and
        # handed back an identifier, or this call did not succeed.
        if not ticket_id:
            raise RuntimeError(
                "node_create_ticket: Linear create_ticket returned an empty "
                "ticket_id — refusing to report status='created' without a "
                "real ticket (OMN-14547 fail-closed guard)."
            )

        return ModelCreateTicketResult(
            status="created",
            route="free_text",
            ticket_id=ticket_id,
            ticket_url=ticket_url,
            title=request.title,
            team=request.team,
            guard_path=guard_path,
            is_seam_ticket=is_seam,
            interfaces_touched=interfaces,
            contract_completeness=contract_completeness,
            description_sha256_before=_sha256(""),
            description_sha256_after=_sha256(description),
            lines_added=description.split("\n") if description else [],
            requirement_report=self._requirement_report(description),
            dry_run=False,
        )


__all__: list[str] = [
    "EnumTicketOperation",
    "HandlerCreateTicket",
    "InstalledPluginTicketGuard",
    "LinearTicketClientProtocol",
    "LinearTicketHttpGateway",
    "ModelCreateTicketRequest",
    "ModelCreateTicketResult",
    "ModelTicketGuardDecision",
    "TicketGuardProtocol",
    "TicketGuardRefusedError",
    "TicketGuardUnavailableError",
    "TicketProjectGatewayProtocol",
    "TicketStateResolverProtocol",
    "TicketTrackerProtocol",
    "build_project_gateway",
    "guard_finding_codes",
    "linear_api_key",
    "locate_ticket_guard",
]
