# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_pr_landing_github_effect (OMN-19831, plan task T9).

One typed command in, one typed completed or failed result out. Every GitHub
call goes through the shared landing transport (``omnimarket.github_landing``),
the same send path node_ci_rerun_effect, node_merge_sweep_auto_merge_arm_effect
and the fix effect's auto-rebase use.

Rules this handler enforces (knowledge-base#94, revision 1 of the plan):

- **dry_run** records the requests the command plans and sends nothing.
- **Quota from headers only.** Every response's ``x-ratelimit-*`` headers
  become the result's :class:`ModelGithubQuotaReading`; the ``rate_limit``
  endpoint is never read. A request whose resource's last reading is under the
  contract's floor, inside that reading's window, is refused with
  ``quota_floor`` before it is sent.
- **Arm and enqueue read first (P1, R4).** One GraphQL read returns the PR's
  head, draft flag, title and labels (hold words, recorded only), open state and the
  repository's live merge policy. The mutation is sent only when the PR is
  open, at the expected head, not draft, and the policy fits the
  operation (auto-merge allowed and no merge queue for an arm; a merge queue
  for an enqueue). The mutation also carries the expected head, so GitHub
  refuses it if the head moves between the read and the mutation.
- **Conditional reads.** read_head_checks and read_pr_state send the last
  ETag, so an unchanged PR answers 304 and costs no quota.
- **Run attempts (F7).** read_head_checks reads each failed copy's run
  attempt from its run's jobs list; rerun_runs reads back the attempt each
  re-run started.
- **Required contexts (OMN-20866).** read_head_checks asked with a base branch
  also reads that branch's required status contexts (classic protection and
  the rulesets in force), so the classifier judges only what blocks a merge.
- **The one-target window (OMN-28609).** With the stored setting
  ``landing_window`` active, or unreadable, an enforced write without a window
  number is refused, asked again before each single write. A command with one
  takes the window road: it takes the bound window row and its dispatch record
  in one transaction, then matches exactly one current grant, reads the
  admission facts and the grant again, marks "may be sent" in one transaction
  with the workflow row's version, and sends one squash at most once. Merged is
  claimed only with the merge commit; anything else is uncertain. What it does
  not do: prove authority at the very moment of sending (the source host
  compares the head alone, as for every merge today), and reopen or recover a
  window.
- **An arm already in place holds (OMN-20866).** When the policy read shows
  auto-merge already armed at the expected head, the arm completes without
  sending the mutation again. An enqueue completes the same way when the PR
  is already in the merge queue or armed to join it.
- **A PR GitHub already reports mergeable is merged (OMN-20866).** GitHub
  refuses to arm auto-merge on a PR whose merge state is clean, unstable or
  has_hooks ("Pull request is in clean status"), so an arm whose policy read
  shows one of those, with no arm in place, sends mergePullRequest with the
  expected head instead. That is the only merge call in this module; it
  passes every refusal an arm passes first.
- **The goal is the last question (OMN-20866).** The row is read again after
  the arm gate and judged once; the send follows with no await in between.
  The transport then hands the call to a worker thread, and the write at the
  code host is not one step with that last read.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import SecretStr, ValidationError

from omnimarket.config.settings import get_settings
from omnimarket.events.pr_landing.model_pr_landing_observation import landing_key
from omnimarket.events.pr_landing_github.model_github_check_run_fact import (
    required_contexts_from_branch_body,
    required_contexts_from_rules_body,
)
from omnimarket.github_landing.github_landing_requests import (
    LIST_PAGE_SIZE,
    branch_request,
    branch_rules_request,
    head_check_runs_request,
    merge_at_head_request,
    pull_request_request,
    run_jobs_request,
    workflow_run_request,
)
from omnimarket.github_landing.github_landing_transport import (
    GithubLandingTransportError,
    UrllibGithubLandingTransport,
)
from omnimarket.github_landing.model_github_http_exchange import (
    GITHUB_GRAPHQL_PATH,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers.floor_fill_state_store_postgres import (
    PostgresFloorStateStore,
)
from omnimarket.handlers.github_quota_readings import GithubQuotaReadings
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.inference.secret_store_resolver import resolve_api_key_async
from omnimarket.models.model_github_pr_merge_state_fact import (
    ModelGithubPrMergeStateFact,
)
from omnimarket.models.pr_landing_github.model_landing_frozen_triple import (
    ModelLandingFrozenTriple,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_event import (
    EnumPrLandingWindowEvent,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_admission import (
    ModelPrLandingWindowAdmission,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
    ModelPrLandingWindowStrictSetting,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_target import (
    ModelPrLandingWindowTarget,
)
from omnimarket.nodes.contract_topics import contract_secret_ref, contract_section
from omnimarket.nodes.node_pr_landing_github_effect.handlers.landing_app_transport_source import (
    LandingAppTransportSource,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.merge_send_rule import (
    _UNGOVERNED_OPERATIONS,
    merge_send_refusal,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.pending_command import (
    is_command_pending,
    load_landing_row,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubFailureReason,
    EnumPrLandingGithubMode,
    EnumPrLandingGithubOperation,
    GithubPrStateParseError,
    ModelGithubCheckRunFact,
    ModelGithubPrStateFact,
    ModelGithubQuotaFloor,
    ModelGithubQuotaHeadersMissingError,
    ModelGithubQuotaReading,
    ModelGithubRunAttempt,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
    ModelPrLandingGithubRequest,
    classify_github_response,
)
from omnimarket.nodes.node_pr_landing_github_effect.models.model_github_check_run_fact import (
    job_attempts_from_jobs_body,
)
from omnimarket.nodes.node_pr_landing_github_effect.protocols import (
    LandingIdentityRefusedError,
    ProtocolLandingMutationTransportSource,
    ProtocolPrLandingGithubTransport,
    ProtocolPrLandingWindowStore,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts import (
    decide_gate,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts_reader import (
    ProjectionGateFactsReader,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.goal_admission import (
    decide_goal,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.mutation_gate import (
    GateFactsFactory,
    mutation_refusal,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    decode_row,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.write_authorization import (
    PendingAnswer,
)

_log = logging.getLogger(__name__)
_CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
_SECRET_NAME = "GITHUB_TOKEN"
# A runaway pagination guard: 10 pages of 100 is far past any real head.
_MAX_PAGES = 10
# GitHub merge states in which the PR merges at once, so GitHub refuses to arm
# auto-merge on it (the immediately mergeable states, OMN-20866).
_MERGEABLE_NOW = frozenset({"clean", "has_hooks", "unstable"})

# The operations that change a PR on GitHub: sent only as the writer App
# (OMN-23777). Reads and re-runs keep the contract's GITHUB_TOKEN.
_APP_IDENTITY_OPERATIONS = frozenset(
    {
        EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
        EnumPrLandingGithubOperation.ENQUEUE,
        EnumPrLandingGithubOperation.UPDATE_BRANCH,
        EnumPrLandingGithubOperation.DISARM,
        EnumPrLandingGithubOperation.CLOSE,
        EnumPrLandingGithubOperation.COMMENT,
        EnumPrLandingGithubOperation.RETARGET,
    }
)

# The operations that change nothing on GitHub. Every other one is a write.
_READ_OPERATIONS = frozenset(
    {
        EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
        EnumPrLandingGithubOperation.READ_PR_STATE,
    }
)
_WINDOW_SETTING_ID = "landing_window"
# The goal answers that admit; every other one, however equal, does not.
_AFFIRMATIVE_GOAL = frozenset({"admitted", "not_required"})
_TICKET = re.compile(r"\bOMN-\d+\b")
_FULL_OID = re.compile(r"[0-9a-f]{40}")

Result = ModelPrLandingGithubCompleted | ModelPrLandingGithubFailed
# The workflow row of one change: its stored payload and version, or None.
LoadLanding = Callable[[str], Awaitable[tuple[str, int] | None]]
WindowSettingReader = Callable[[], ModelPrLandingWindowSetting | None]


def read_merge_lane() -> str | None:
    """This node's own ``merge_lane`` word; None when the contract holds none."""
    try:
        word = contract_section(_CONTRACT_PATH, "landing_config", "merge_lane")
    except ValueError:
        return None
    return word if isinstance(word, str) else None


def read_merge_window_setting() -> ModelPrLandingWindowSetting | None:
    """``landing_window`` for a merge: true or false and whole seconds, nothing coerced."""
    try:
        return load_store_setting(_WINDOW_SETTING_ID, ModelPrLandingWindowStrictSetting)
    except NodeOverlayNotFoundError:
        return None


def read_window_setting() -> ModelPrLandingWindowSetting | None:
    """The stored ``landing_window``; None only when there is no such record.

    A store that does not answer or a malformed record raises, so that it is
    never read as "not set".
    """
    try:
        return load_store_setting(_WINDOW_SETTING_ID, ModelPrLandingWindowSetting)
    except NodeOverlayNotFoundError:
        return None


# --- the window's four decisions (pure) -------------------------------------


def grant_matches(
    grants: Sequence[ModelPrLandingWindowGrant | None],
    target: ModelPrLandingWindowTarget,
    now: datetime,
) -> tuple[ModelPrLandingWindowGrant | None, EnumPrLandingWindowRefusal | None]:
    """Return the matching grant or the first refusal reason."""
    if not grants:
        return None, EnumPrLandingWindowRefusal.NO_GRANT
    if len(grants) > 1:
        return None, EnumPrLandingWindowRefusal.SECOND_GRANT
    grant = grants[0]
    if grant is None:
        return None, EnumPrLandingWindowRefusal.MALFORMED_GRANT
    if grant.issued_at > now:
        return None, EnumPrLandingWindowRefusal.FUTURE_GRANT
    if grant.expires_at <= now:
        return None, EnumPrLandingWindowRefusal.EXPIRED_GRANT
    if grant.repository != target.repository:
        return None, EnumPrLandingWindowRefusal.MISMATCH_REPOSITORY
    if grant.pr_number != target.pr_number:
        return None, EnumPrLandingWindowRefusal.MISMATCH_PR_NUMBER
    if grant.pr_node_id != target.pr_node_id:
        return None, EnumPrLandingWindowRefusal.MISMATCH_PR_NODE_ID
    if grant.head_sha != target.head_sha:
        return None, EnumPrLandingWindowRefusal.MISMATCH_HEAD_SHA
    if grant.base_ref != target.base_ref:
        return None, EnumPrLandingWindowRefusal.MISMATCH_BASE_REF
    if grant.base_sha != target.base_sha:
        return None, EnumPrLandingWindowRefusal.MISMATCH_BASE_SHA
    if grant.ticket != target.ticket:
        return None, EnumPrLandingWindowRefusal.MISMATCH_TICKET
    if grant.dispatch_id != target.dispatch_id:
        return None, EnumPrLandingWindowRefusal.MISMATCH_DISPATCH_ID
    if grant.method != target.method:
        return None, EnumPrLandingWindowRefusal.MISMATCH_METHOD
    return grant, None


def window_allows(
    operation: str,
    merge_method: str,
    expected_head_sha: str,
    state: ModelGithubPrStateFact,
    armed_readable: bool,
) -> EnumPrLandingWindowRefusal | None:
    """Return the first landing-window refusal, or None when an immediate squash is allowed."""
    if operation != "arm_auto_merge" or merge_method != "SQUASH":
        return EnumPrLandingWindowRefusal.NOT_AN_IMMEDIATE_SQUASH
    if not armed_readable:
        return EnumPrLandingWindowRefusal.ARMED_STATE_UNREADABLE
    if state.state != "open" or state.merged:
        return EnumPrLandingWindowRefusal.NOT_OPEN
    if state.draft:
        return EnumPrLandingWindowRefusal.IS_DRAFT
    if state.head_sha != expected_head_sha:
        return EnumPrLandingWindowRefusal.HEAD_MOVED
    if state.mergeable_state != "clean":
        return EnumPrLandingWindowRefusal.NOT_CLEAN
    if state.auto_merge_armed:
        return EnumPrLandingWindowRefusal.ARMED
    if state.in_merge_queue is not False:
        return EnumPrLandingWindowRefusal.QUEUED
    if state.merge_queue_enabled is not False:
        return EnumPrLandingWindowRefusal.MERGE_QUEUE_REQUIRED
    return None


def admission_holds(
    at_issue: ModelPrLandingWindowAdmission, now: ModelPrLandingWindowAdmission
) -> tuple[EnumPrLandingWindowRefusal, str] | None:
    """Return refusal for a landing-window admission or None if still admitted."""
    for name in (
        "head_sha",
        "base_ref",
        "base_sha",
        "dispatch_pending",
        "goal_verdict",
        "holds",
        "kill_switch",
        "mode",
        "proof_head_sha",
    ):
        if getattr(now, name) is None:
            return (EnumPrLandingWindowRefusal.ADMISSION_UNREAD, name)
    if now.kill_switch is True:
        return (EnumPrLandingWindowRefusal.KILL_SWITCH, "kill_switch")
    if now.proof_head_sha != now.head_sha:
        return (EnumPrLandingWindowRefusal.PROOF_MISSING, "proof_head_sha")
    if now.dispatch_pending is False:
        return (EnumPrLandingWindowRefusal.ADMISSION_CHANGED, "dispatch_pending")
    for name in (
        "head_sha",
        "base_ref",
        "base_sha",
        "dispatch_pending",
        "goal_verdict",
        "holds",
        "kill_switch",
        "mode",
        "proof_head_sha",
    ):
        if getattr(now, name) != getattr(at_issue, name):
            return (EnumPrLandingWindowRefusal.ADMISSION_CHANGED, name)
    # Two equal answers that do not admit are still no admission.
    if now.goal_verdict not in _AFFIRMATIVE_GOAL:
        return (EnumPrLandingWindowRefusal.GATE_REFUSED, "goal_verdict")
    return None


def window_step(
    state: EnumPrLandingWindowState, event: EnumPrLandingWindowEvent
) -> EnumPrLandingWindowState | None:
    """Return the next landing-window state, or None if the event is refused."""
    if (
        state == EnumPrLandingWindowState.CLOSED
        and event == EnumPrLandingWindowEvent.OPEN
    ):
        return EnumPrLandingWindowState.OPEN
    if (
        state == EnumPrLandingWindowState.OPEN
        and event == EnumPrLandingWindowEvent.CONSUME
    ):
        return EnumPrLandingWindowState.CONSUMED
    if (
        state == EnumPrLandingWindowState.CONSUMED
        and event == EnumPrLandingWindowEvent.MARK
    ):
        return EnumPrLandingWindowState.MAY_BE_SENT
    if (
        state == EnumPrLandingWindowState.CONSUMED
        and event == EnumPrLandingWindowEvent.REFUSE
    ):
        return EnumPrLandingWindowState.UNSENT
    if (
        state == EnumPrLandingWindowState.MAY_BE_SENT
        and event == EnumPrLandingWindowEvent.WITHHOLD
    ):
        return EnumPrLandingWindowState.UNSENT
    if (
        state == EnumPrLandingWindowState.CONSUMED
        and event == EnumPrLandingWindowEvent.RECOVER
    ):
        return EnumPrLandingWindowState.UNSENT
    if (
        state == EnumPrLandingWindowState.MAY_BE_SENT
        and event == EnumPrLandingWindowEvent.ANSWER_MERGED
    ):
        return EnumPrLandingWindowState.RECONCILED
    if (
        state == EnumPrLandingWindowState.MAY_BE_SENT
        and event == EnumPrLandingWindowEvent.ANSWER_UNKNOWN
    ):
        return EnumPrLandingWindowState.UNCERTAIN
    if (
        state == EnumPrLandingWindowState.MAY_BE_SENT
        and event == EnumPrLandingWindowEvent.RECOVER
    ):
        return EnumPrLandingWindowState.UNCERTAIN
    if (
        state
        in (
            EnumPrLandingWindowState.CONSUMED,
            EnumPrLandingWindowState.UNSENT,
            EnumPrLandingWindowState.RECONCILED,
        )
        and event == EnumPrLandingWindowEvent.CLOSE
    ):
        return EnumPrLandingWindowState.CLOSED
    return None


def _settle_unsent_after_mark(
    store: ProtocolPrLandingWindowStore,
    window_key: str,
    marked_version: int,
    execution: str,
    reason: str,
) -> bool:
    """MAY_BE_SENT to UNSENT, only by the holder of the mark that knows it sent nothing."""
    try:
        stored = store.load(window_key)
        row = _parse_window_row(stored.payload)
        if row is None or row.execution_id != execution:
            return False
        state = window_step(row.state, EnumPrLandingWindowEvent.WITHHOLD)
        if state is None:
            return False
        ended = row.model_copy(update={"state": state, "reason": reason})
        return store.compare_and_set(
            window_key, marked_version, marked_version + 1, ended.model_dump_json()
        )
    except Exception:
        # Unclear: nothing is sent; the row is UNSENT or still MAY_BE_SENT.
        _log.exception("the unsent ending after the mark is unclear")
        return False


def _one_grant(
    store: ProtocolPrLandingWindowStore,
    window_number: int,
    target: ModelPrLandingWindowTarget,
    now: datetime,
) -> tuple[ModelPrLandingWindowGrant | None, EnumPrLandingWindowRefusal | None]:
    """Read the window's grants and return the one that fits, or why none does."""
    prefix = f"landing_window|grant|{target.repository}|{window_number}|"
    grants: Sequence[ModelPrLandingWindowGrant | None] = tuple(
        _parse_grant(payload) for payload in store.load_prefix(prefix)
    )
    found, why = grant_matches(grants, target, now)
    if found is None:
        return None, why or EnumPrLandingWindowRefusal.NO_GRANT
    if found.window_number != window_number:
        return None, EnumPrLandingWindowRefusal.NO_GRANT
    if found.admission_digest != ModelPrLandingWindowGrant.digest_of(found.admission):
        return None, EnumPrLandingWindowRefusal.ADMISSION_DIGEST_WRONG
    return found, None


def _misfit_of_command(
    store: ProtocolPrLandingWindowStore,
    row: ModelPrLandingWindowRow,
    command: ModelPrLandingGithubRequest,
    now: datetime,
) -> EnumPrLandingWindowRefusal | None:
    """Why this command is not the one the window's single grant names, else None.

    Asked before the window is used up. Only what the command itself carries is
    compared; the base, the ticket and the method are the grant's own here and
    are judged against the change after the window is owned. A missing, second,
    unreadable or timed-out grant is left to the owner, which names it.
    """
    prefix = f"landing_window|grant|{row.repository}|{row.window_number}|"
    grants = tuple(_parse_grant(payload) for payload in store.load_prefix(prefix))
    if len(grants) != 1 or grants[0] is None:
        return None
    grant = grants[0]
    if row.grant_id not in (None, grant.grant_id):
        return EnumPrLandingWindowRefusal.NOT_THE_WINDOWS_CHANGE
    asked = ModelPrLandingWindowTarget(
        repository=command.repository,
        pr_number=command.pr_number,
        pr_node_id=command.pr_node_id or "",
        head_sha=command.required_head_sha(),
        base_ref=grant.base_ref,
        base_sha=grant.base_sha,
        ticket=grant.ticket,
        dispatch_id=command.dispatch_id or "",
        method=command.merge_method,
    )
    why = grant_matches((grant,), asked, now)[1]
    return why if why is not None and why.name.startswith("MISMATCH_") else None


def _guard_names() -> tuple[str, str]:
    """The workflow table and key column the may-be-sent mark is guarded on."""
    return (
        str(contract_section(_CONTRACT_PATH, "window_store", "workflow_table")),
        str(contract_section(_CONTRACT_PATH, "window_store", "workflow_key_column")),
    )


def window_merge_at_head_request(
    pr_node_id: str, expected_head_sha: str
) -> ModelGithubHttpRequest:
    """The one squash of a window: the shared merge, also asking for the merge commit."""
    shared = merge_at_head_request(pr_node_id, "SQUASH", expected_head_sha)
    body = dict(shared.body or {})
    body["query"] = str(body["query"]).replace(
        "number merged }", "number merged mergeCommit { oid } }"
    )
    return shared.model_copy(update={"body": body})


def _postgres_window_store(
    setting: ModelPrLandingWindowSetting,
) -> ProtocolPrLandingWindowStore:
    table = contract_section(_CONTRACT_PATH, "window_store", "table")
    schema = contract_section(_CONTRACT_PATH, "window_store", "schema")
    dsn = get_settings().omnibase_infra_db_url.get_secret_value().strip()
    if not dsn or not isinstance(table, str) or not isinstance(schema, str):
        raise ValueError("the window store is not configured")
    return PostgresFloorStateStore.from_values(
        dsn=SecretStr(dsn),
        schema_name=schema,
        table_name=table,
        connect_timeout_seconds=setting.store_connect_timeout_seconds,
    )


def _parse_grant(payload: str) -> ModelPrLandingWindowGrant | None:
    try:
        return ModelPrLandingWindowGrant.model_validate_json(payload)
    except ValidationError:
        return None


def _parse_window_row(payload: str | None) -> ModelPrLandingWindowRow | None:
    if payload is None:
        return None
    try:
        return ModelPrLandingWindowRow.model_validate_json(payload)
    except ValidationError:
        return None


def _armed_state_readable(body: Any) -> bool:
    """``autoMergeRequest`` must be null or an object naming its merge method."""
    try:
        armed = body["data"]["repository"]["pullRequest"]["autoMergeRequest"]
    except (KeyError, TypeError):
        return False
    return armed is None or (
        isinstance(armed, dict) and isinstance(armed.get("mergeMethod"), str)
    )


def _merge_commit_of_answer(body: object, pr_number: int) -> str | None:
    """The merge commit only when the answer names the asked change and merged=true."""
    if not isinstance(body, dict):
        return None
    data = body.get("data")
    merge = data.get("mergePullRequest") if isinstance(data, dict) else None
    pr = merge.get("pullRequest") if isinstance(merge, dict) else None
    if not isinstance(pr, dict) or body.get("errors"):
        return None
    if pr.get("number") != pr_number or pr.get("merged") is not True:
        return None
    commit = pr.get("mergeCommit")
    oid = commit.get("oid") if isinstance(commit, dict) else None
    return oid if isinstance(oid, str) and _FULL_OID.fullmatch(oid) else None


class _RefusedError(Exception):
    """Internal: carries the typed failure out of a multi-request operation."""

    def __init__(self, failed: ModelPrLandingGithubFailed) -> None:
        super().__init__(failed.detail)
        self.failed = failed


def _resource_of(request: ModelGithubHttpRequest) -> str:
    return "graphql" if request.path == GITHUB_GRAPHQL_PATH else "core"


class _Exchange:
    """The requests one command sent, their statuses and the last quota reading."""

    def __init__(
        self,
        handler: HandlerPrLandingGithubEffect,
        command: ModelPrLandingGithubRequest,
        transport: ProtocolPrLandingGithubTransport,
        *,
        identity: str | None = None,
    ) -> None:
        self._handler = handler
        self.command = command
        self._transport = transport
        self._identity = handler.identity if identity is None else identity
        self.identity = self._identity
        self.sent: list[ModelGithubHttpRequest] = []
        self.statuses: list[int] = []
        self.quota: ModelGithubQuotaReading | None = None

    def failed(
        self,
        reason: EnumPrLandingGithubFailureReason,
        detail: str,
        *,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
        quota: ModelGithubQuotaReading | None = None,
        pr_state: ModelGithubPrMergeStateFact | None = None,
    ) -> _RefusedError:
        command = self.command
        return _RefusedError(
            ModelPrLandingGithubFailed(
                correlation_id=command.correlation_id,
                operation=command.operation,
                mode=command.mode,
                repository=command.repository,
                pr_number=command.pr_number,
                head_sha=command.head_sha,
                reason=reason,
                detail=detail or reason.value,
                http_status=http_status,
                retry_after_seconds=retry_after_seconds,
                pr_state=pr_state,
                quota=quota if quota is not None else self.quota,
            )
        )

    def refuse_under_floor(self, request: ModelGithubHttpRequest) -> None:
        """Refuse a request whose resource's last reading is under the floor."""
        resource = _resource_of(request)
        floor_reading = self._handler.floor_refusal(resource, self._identity)
        if floor_reading is not None:
            raise self.failed(
                EnumPrLandingGithubFailureReason.QUOTA_FLOOR,
                (
                    f"{resource} remaining {floor_reading.remaining} is under the "
                    f"contract floor until {floor_reading.reset}; no call made"
                ),
                quota=floor_reading,
            )

    async def send(
        self, request: ModelGithubHttpRequest, *, floor_checked: bool = False
    ) -> ModelGithubHttpResponse:
        """Send one request; raise :class:`_RefusedError` with the typed failure.

        ``floor_checked`` is set by the write that asked before its last
        authorization, so nothing is read between that decision and the send.
        """
        if not floor_checked:
            self.refuse_under_floor(request)
        try:
            response = await self._transport.send(request)
        except (GithubLandingTransportError, OSError) as exc:
            raise self.failed(
                EnumPrLandingGithubFailureReason.TRANSPORT_ERROR, str(exc)
            ) from None
        self.sent.append(request)
        self.statuses.append(response.status)
        try:
            reading = ModelGithubQuotaReading.from_response_headers(
                response.headers, identity=self._identity
            )
        except ModelGithubQuotaHeadersMissingError as exc:
            if self.quota is None:
                raise self.failed(
                    EnumPrLandingGithubFailureReason.TRANSPORT_ERROR,
                    f"HTTP {response.status} from {request.path}: {exc}",
                ) from None
        else:
            self.quota = reading
            self._handler.quota_readings.record(reading)
        reason = classify_github_response(self.command.operation, response)
        if reason is not None:
            raise self.failed(
                reason,
                response.message(),
                http_status=response.status,
                retry_after_seconds=response.retry_after_seconds(),
            )
        return response

    def completed(
        self,
        *,
        not_modified: bool = False,
        etag: str | None = None,
        check_runs: tuple[ModelGithubCheckRunFact, ...] = (),
        required_contexts: tuple[str, ...] | None = None,
        pr_state: ModelGithubPrMergeStateFact | None = None,
        started_attempts: tuple[ModelGithubRunAttempt, ...] = (),
        holds_without_force: tuple[str, ...] = (),
    ) -> ModelPrLandingGithubCompleted:
        command = self.command
        return ModelPrLandingGithubCompleted(
            correlation_id=command.correlation_id,
            operation=command.operation,
            mode=command.mode,
            repository=command.repository,
            pr_number=command.pr_number,
            head_sha=command.head_sha,
            requests=tuple(self.sent),
            http_statuses=tuple(self.statuses),
            not_modified=not_modified,
            etag=etag,
            check_runs=check_runs,
            required_contexts=required_contexts,
            pr_state=pr_state,
            started_attempts=started_attempts,
            holds_without_force=holds_without_force,
            quota=self.quota,
        )


class HandlerPrLandingGithubEffect:
    """EFFECT: run one PR landing GitHub operation and report it typed.

    ``transport`` is injected in tests (the recorded fake). Without one, the
    handler builds the live urllib transport per call from the contract-declared
    ``GITHUB_TOKEN`` ref. Quota readings are kept per resource across calls, so
    the floor applies to the next call after a low reading.
    """

    def __init__(
        self,
        transport: ProtocolPrLandingGithubTransport | None = None,
        *,
        quota_floor: ModelGithubQuotaFloor | None = None,
        clock: Callable[[], float] = time.time,
        quota_readings: GithubQuotaReadings | None = None,
        mutation_transport_source: ProtocolLandingMutationTransportSource | None = None,
        gate_facts_factory: GateFactsFactory = ProjectionGateFactsReader,
        command_pending: Callable[
            [ModelPrLandingGithubRequest, ModelGithubPrStateFact],
            Awaitable[PendingAnswer],
        ]
        | None = None,
        window_setting: WindowSettingReader = read_window_setting,
        merge_setting: WindowSettingReader | None = None,
        window_store: Callable[
            [ModelPrLandingWindowSetting], ProtocolPrLandingWindowStore
        ] = _postgres_window_store,
        load_landing: LoadLanding = load_landing_row,
    ) -> None:
        self._window_setting = window_setting
        # A merge reads the record strictly; an injected reader serves both.
        self._merge_setting = merge_setting or (
            read_merge_window_setting
            if window_setting is read_window_setting
            else window_setting
        )
        self._window_store = window_store
        self._load_landing = load_landing
        self._transport = transport
        # Mutations go out as the writer App (OMN-23777). With no source given
        # and no transport injected (the production wiring) the App source is
        # the default; an injected transport with no source serves every
        # operation, which is the recorded-fake seam of the unit tests.
        self._mutation_source: ProtocolLandingMutationTransportSource | None = (
            mutation_transport_source
            if mutation_transport_source is not None
            else (LandingAppTransportSource() if transport is None else None)
        )
        self._floor = quota_floor or ModelGithubQuotaFloor.from_contract(_CONTRACT_PATH)
        self._publish_check_start = (
            contract_section(_CONTRACT_PATH, "check_run_evidence", "publish_started_at")
            is True
        )
        self._clock = clock
        self._gate_facts_factory = gate_facts_factory
        self._command_pending = command_pending or self._pending_by_row
        self.identity = contract_secret_ref(_CONTRACT_PATH, _SECRET_NAME)
        self.quota_readings = (
            GithubQuotaReadings() if quota_readings is None else quota_readings
        )

    # --- quota ----------------------------------------------------------------

    def floor_refusal(
        self, resource: str, identity: str
    ) -> ModelGithubQuotaReading | None:
        """The last reading of ``identity`` for ``resource`` when under the floor, in its window."""
        reading = self.quota_readings.last(resource, identity)
        if reading is None or self._clock() >= reading.reset:
            return None
        if self._floor.refusal(reading) is None:
            return None
        return reading

    # --- entry point ----------------------------------------------------------

    async def handle(self, request: ModelPrLandingGithubRequest) -> Result:
        """Run the command; dry_run records its planned requests and sends nothing."""
        if request.mode is EnumPrLandingGithubMode.DRY_RUN:
            return ModelPrLandingGithubCompleted(
                correlation_id=request.correlation_id,
                operation=request.operation,
                mode=request.mode,
                repository=request.repository,
                pr_number=request.pr_number,
                head_sha=request.head_sha,
                requests=request.to_http_requests(),
                http_statuses=(),
                quota=None,
            )
        if request.window_number is None and request.operation not in _READ_OPERATIONS:
            closed = (
                await self._window_closes()
                if request.operation in _UNGOVERNED_OPERATIONS
                else await self._merge_closes(request)
            )
            if closed is not None:
                return self._window_refused(request, closed)
        identity: str | None = None
        transport: ProtocolPrLandingGithubTransport | None = None
        if (
            request.operation in _APP_IDENTITY_OPERATIONS
            and self._mutation_source is not None
        ):
            # Before any request, the policy read included.
            try:
                transport = await self._mutation_source.transport_for(
                    request.repository
                )
            except LandingIdentityRefusedError as refused:
                return self._identity_refusal(request, refused)
            identity = self._mutation_source.identity
        if transport is None:
            transport = self._transport or await self._live_transport()
        exchange = _Exchange(self, request, transport, identity=identity)
        try:
            result: Result = (
                await self._run(exchange)
                if request.window_number is None
                else await self._window_merge(exchange)
            )
        except _RefusedError as refused:
            result = refused.failed
        _log.info(
            "pr-landing github %s %s#%s mode=%s -> %s",
            request.operation.value,
            request.repository,
            request.pr_number,
            request.mode.value,
            getattr(result, "reason", "completed"),
        )
        return result

    def _identity_refusal(
        self, request: ModelPrLandingGithubRequest, refused: LandingIdentityRefusedError
    ) -> ModelPrLandingGithubFailed:
        _log.info(
            "pr-landing github %s %s#%s refused before any request: %s",
            request.operation.value,
            request.repository,
            request.pr_number,
            refused.reason.value,
        )
        return ModelPrLandingGithubFailed(
            correlation_id=request.correlation_id,
            operation=request.operation,
            mode=request.mode,
            repository=request.repository,
            pr_number=request.pr_number,
            head_sha=request.head_sha,
            reason=refused.reason,
            detail=refused.detail,
            http_status=None,
            retry_after_seconds=None,
            pr_state=None,
            quota=None,
        )

    # --- the window -----------------------------------------------------------

    async def _window_closes(self) -> EnumPrLandingWindowRefusal | None:
        """Why a write without a window number may not be sent now, or None."""
        try:
            setting = await asyncio.to_thread(self._window_setting)
        except Exception:
            _log.exception("the landing_window setting cannot be read")
            return EnumPrLandingWindowRefusal.SETTING_UNREADABLE
        if setting is None or not setting.active:
            return None
        return EnumPrLandingWindowRefusal.WRITE_OUTSIDE_WINDOW

    @cached_property
    def _merge_lane(self) -> str | None:
        return read_merge_lane()

    def _setting_for_merge(self) -> WindowSettingReader:
        return (
            self._window_setting
            if self._merge_lane == "ordinary"
            else self._merge_setting
        )

    async def _merge_closes(
        self, command: ModelPrLandingGithubRequest
    ) -> EnumPrLandingWindowRefusal | None:
        """The entry look of an unnumbered merge, arm or enqueue."""
        setting: ModelPrLandingWindowSetting | None = None
        unreadable = False
        try:
            setting = await asyncio.to_thread(self._setting_for_merge())
        except Exception:
            _log.exception("the landing_window setting cannot be read")
            unreadable = True
        return merge_send_refusal(
            self._merge_lane,
            command.operation,
            command.window_number,
            setting,
            unreadable,
        )

    def _window_refused(
        self,
        command: ModelPrLandingGithubRequest,
        reason: EnumPrLandingWindowRefusal,
    ) -> ModelPrLandingGithubFailed:
        _log.info(
            "pr-landing window refused %s %s#%s: %s",
            command.operation.value,
            command.repository,
            command.pr_number,
            reason.value,
        )
        return ModelPrLandingGithubFailed(
            correlation_id=command.correlation_id,
            operation=command.operation,
            mode=command.mode,
            repository=command.repository,
            pr_number=command.pr_number,
            head_sha=command.head_sha,
            reason=EnumPrLandingGithubFailureReason.WINDOW_REFUSED,
            detail=reason.value,
            http_status=None,
            retry_after_seconds=None,
            pr_state=None,
            quota=None,
        )

    def _window_not_this_change(
        self,
        command: ModelPrLandingGithubRequest,
        reason: EnumPrLandingWindowRefusal,
    ) -> ModelPrLandingGithubFailed:
        return self._window_refused(command, reason).model_copy(
            update={
                "reason": EnumPrLandingGithubFailureReason.WINDOW_NOT_THIS_CHANGE,
            }
        )

    async def _pending_by_row(
        self,
        command: ModelPrLandingGithubRequest,
        policy_read: ModelGithubPrStateFact,
    ) -> PendingAnswer:
        """The pending check, plus membership: a window dispatch never goes ordinary."""

        async def loaded(key: str) -> tuple[str, int] | None:
            # Every read asks the store, and membership is judged on that row.
            stored = await self._load_landing(key)
            if stored is not None and command.window_number is None:
                member = decode_row(stored[0]).window
                if (
                    member is not None
                    and member.correlation_id == command.correlation_id
                ):
                    return None
            return stored

        return await is_command_pending(command, policy_read, load=loaded)

    async def _send_write(
        self, exchange: _Exchange, request: ModelGithubHttpRequest
    ) -> ModelGithubHttpResponse:
        """One write without a window number, asked about right before it is sent."""
        closed = await self._window_closes()
        if closed is not None:
            raise _RefusedError(self._window_refused(exchange.command, closed))
        return await exchange.send(request)

    async def _window_merge(self, exchange: _Exchange) -> ModelPrLandingGithubCompleted:
        """One grant, one change, at most one squash, and an ending that is true.

        The store calls block on purpose: nothing else of this process may run
        between the "may be sent" mark and the send.
        """
        command = exchange.command
        number = command.window_number
        if number is None or command.dispatch_id is None:
            raise ValueError("not a window command")
        reasons = EnumPrLandingWindowRefusal
        refused = self._window_refused
        reader = self._setting_for_merge()
        setting: ModelPrLandingWindowSetting | None = None
        unreadable = False
        try:
            setting = reader()
        except Exception:
            _log.exception("the landing_window setting cannot be read")
            unreadable = True
        entry = merge_send_refusal(
            self._merge_lane, command.operation, number, setting, unreadable
        )
        if entry is not None or setting is None:
            raise _RefusedError(refused(command, entry or reasons.WRITE_OUTSIDE_WINDOW))

        guard_table, guard_column = _guard_names()

        # First act: own the dispatch, and the bound window row, before any
        # decision about the change.
        window_key = f"landing_window|row|{command.repository}"
        record_key = f"landing_window|dispatch|{command.repository}|{number}|{command.dispatch_id}"
        execution = uuid4().hex
        try:
            store = self._window_store(setting)
            stored = store.load(window_key)
            row = _parse_window_row(stored.payload)
            cause: EnumPrLandingWindowRefusal | None = None
            misfit: EnumPrLandingWindowRefusal | None = None
            consumed: ModelPrLandingWindowRow | None = None
            if row is None:
                cause = reasons.BINDING_UNREADABLE
            elif (
                window_step(row.state, EnumPrLandingWindowEvent.CONSUME) is None
                or row.window_number != number
                or row.repository != command.repository
                or row.pr_node_id != command.pr_node_id
            ):
                cause = reasons.NOT_THE_WINDOWS_CHANGE
            elif (
                misfit := _misfit_of_command(
                    store, row, command, datetime.fromtimestamp(self._clock(), UTC)
                )
            ) is None:
                consumed = row.model_copy(
                    update={
                        "state": EnumPrLandingWindowState.CONSUMED,
                        "execution_id": execution,
                        "dispatch_id": command.dispatch_id,
                    }
                )
            # A command the single grant does not name takes nothing: no
            # dispatch record, and the window stays open for the one it names.
            outcome = (
                "misfit"
                if misfit
                else store.first_act(
                    record_key,
                    json.dumps({"outcome": "holds", "execution_id": execution}),
                    json.dumps(
                        {
                            "outcome": "refused",
                            "execution_id": execution,
                            "reason": (cause or reasons.NOT_THE_WINDOWS_CHANGE).value,
                        }
                    ),
                    window_key,
                    stored.version,
                    None if consumed is None else consumed.model_dump_json(),
                )
            )
        except Exception:
            # Unclear counts as not done: nothing is sent.
            _log.exception("the window store cannot be read or written")
            raise _RefusedError(refused(command, reasons.STORE_UNREADABLE)) from None
        if misfit is not None:
            raise _RefusedError(refused(command, misfit))
        if outcome == "duplicate":
            raise _RefusedError(refused(command, reasons.NOT_MINE))
        if outcome == "lost" or consumed is None:
            why = cause or reasons.NOT_THE_WINDOWS_CHANGE
            raise _RefusedError(self._window_not_this_change(command, why))

        # The owner: every refusal from here to the mark ends the row unsent.
        version = stored.version + 1
        try:
            state, guard, target, grant = await self._window_admit(
                exchange, store, setting, consumed
            )
        except _RefusedError as stop:
            self._end_unsent(store, window_key, version, consumed, stop.failed.detail)
            raise
        except Exception:
            _log.exception("the window's last reads failed")
            self._end_unsent(
                store, window_key, version, consumed, reasons.ADMISSION_UNREAD.value
            )
            raise _RefusedError(refused(command, reasons.ADMISSION_UNREAD)) from None

        marked = consumed.model_copy(
            update={"state": EnumPrLandingWindowState.MAY_BE_SENT}
        )
        try:
            landed = store.compare_and_set_guarded(
                window_key,
                version,
                marked.model_dump_json(),
                guard_table=guard_table,
                guard_key_column=guard_column,
                guard_key=landing_key(command.repository, command.pr_number),
                guard_version=guard,
            )
        except Exception:
            # Unclear: send nothing, leave the row for a reader.
            _log.exception("the may-be-sent mark is unclear")
            raise _RefusedError(refused(command, reasons.MARK_LOST)) from None
        if not landed:
            self._end_unsent(
                store, window_key, version, consumed, reasons.MARK_LOST.value
            )
            raise _RefusedError(refused(command, reasons.MARK_LOST))

        # The last step before the changing request: the record can vanish
        # during the guarded write. What passes between this look and the
        # request itself no program here can close.
        late = self._last_look(
            store, window_key, version + 1, execution, setting, target, grant
        )
        if late is not None:
            _settle_unsent_after_mark(
                store, window_key, version + 1, execution, late.value
            )
            raise _RefusedError(refused(command, late))

        commit = await self._send_window_merge(exchange, state)
        event = (
            EnumPrLandingWindowEvent.ANSWER_MERGED
            if commit
            else EnumPrLandingWindowEvent.ANSWER_UNKNOWN
        )
        ended = marked.model_copy(
            update={
                "state": window_step(marked.state, event),
                "merge_commit_sha": commit,
                "reason": None if commit else reasons.OUTCOME_UNCERTAIN.value,
            }
        )
        try:
            written = store.compare_and_set(
                window_key, version + 1, version + 2, ended.model_dump_json()
            )
        except Exception:
            _log.exception("the window's ending could not be written")
            written = False
        if not written or commit is None:
            raise _RefusedError(refused(command, reasons.OUTCOME_UNCERTAIN))
        return exchange.completed(pr_state=state)

    def _end_unsent(
        self,
        store: ProtocolPrLandingWindowStore,
        window_key: str,
        version: int,
        consumed: ModelPrLandingWindowRow,
        reason: str,
    ) -> None:
        state = window_step(consumed.state, EnumPrLandingWindowEvent.REFUSE)
        ended = consumed.model_copy(update={"state": state, "reason": reason})
        try:
            store.compare_and_set(
                window_key, version, version + 1, ended.model_dump_json()
            )
        except Exception:
            _log.exception("the unsent ending could not be written")

    async def _window_admit(
        self,
        exchange: _Exchange,
        store: ProtocolPrLandingWindowStore,
        setting: ModelPrLandingWindowSetting,
        consumed: ModelPrLandingWindowRow,
    ) -> tuple[
        ModelGithubPrMergeStateFact,
        int,
        ModelPrLandingWindowTarget,
        ModelPrLandingWindowGrant,
    ]:
        """The decisions of the owner and the last reads, the workflow row last."""
        command = exchange.command
        reasons = EnumPrLandingWindowRefusal

        def stop(reason: EnumPrLandingWindowRefusal) -> _RefusedError:
            return _RefusedError(self._window_refused(command, reason))

        response = await exchange.send(command.to_http_requests()[0])
        try:
            state = ModelGithubPrMergeStateFact.from_policy_read(response.body)
        except (GithubPrStateParseError, ValueError):
            raise stop(reasons.ADMISSION_UNREAD) from None
        if (
            state.pr_number != command.pr_number
            or state.pr_node_id != command.pr_node_id
        ):
            raise stop(reasons.MISMATCH_PR_NODE_ID)
        branch = await exchange.send(branch_request(command.repository, state.base_ref))
        commit = branch.body.get("commit") if isinstance(branch.body, dict) else None
        tip = commit.get("sha") if isinstance(commit, dict) else None
        tickets = set(_TICKET.findall(state.title))
        if not isinstance(tip, str) or len(tickets) != 1:
            raise stop(reasons.ADMISSION_UNREAD)
        target = ModelPrLandingWindowTarget(
            repository=command.repository,
            pr_number=command.pr_number,
            pr_node_id=state.pr_node_id,
            head_sha=state.head_sha,
            base_ref=state.base_ref,
            base_sha=tip,
            ticket=tickets.pop(),
            dispatch_id=command.dispatch_id or "",
            method=command.merge_method,
        )
        window_number = command.window_number or 0

        def one_grant() -> ModelPrLandingWindowGrant:
            found, why = _one_grant(
                store,
                window_number,
                target,
                datetime.fromtimestamp(self._clock(), UTC),
            )
            if found is None:
                raise stop(why or reasons.NO_GRANT)
            return found

        grant = one_grant()
        why = window_allows(
            command.operation.value,
            command.merge_method,
            command.required_head_sha(),
            state,
            _armed_state_readable(response.body),
        )
        if why is not None:
            raise stop(why)

        admission, guard = await self._window_admission(command, state, tip)
        differs = admission_holds(grant.admission, admission)
        if differs is not None:
            raise stop(differs[0])
        # The base tip is read a second time, as late as a read may still await.
        branch = await exchange.send(branch_request(command.repository, state.base_ref))
        commit = branch.body.get("commit") if isinstance(branch.body, dict) else None
        if (commit.get("sha") if isinstance(commit, dict) else None) != tip:
            raise stop(reasons.MISMATCH_BASE_SHA)
        # Grant, setting and quota are read before the gate, whose last act is
        # the second read of the workflow row: nothing follows it but the mark.
        if one_grant() != grant:
            raise stop(reasons.ADMISSION_CHANGED)
        if not setting.active or self._setting_for_merge()() != setting:
            raise stop(reasons.ADMISSION_CHANGED)
        # A call the quota floor would refuse is known unsent, so ask before the mark.
        if self.floor_refusal("graphql", exchange.identity) is not None:
            raise stop(reasons.GATE_REFUSED)
        # Kill switch, mode, served base, wave cap, ledger freshness, the
        # dispatch still pending, the row and the goal judgment it was sent on.
        refusal_code, _holds = await mutation_refusal(
            command.repository,
            command.pr_number,
            command.required_head_sha(),
            clock=self._clock,
            operation=command.operation,
            base_ref=state.base_ref,
            reader_factory=self._gate_facts_factory,
            command_pending=lambda: self._command_pending(command, state),
            title=state.title,
            labels=state.labels,
        )
        if refusal_code is not None:
            # A goal or row refusal keeps its own name; a policy one is the gate's.
            if refusal_code.startswith("goal_") or ": " in refusal_code:
                raise exchange.failed(
                    EnumPrLandingGithubFailureReason.GATE_WITHHELD,
                    refusal_code,
                    pr_state=state,
                )
            raise stop(reasons.GATE_REFUSED)
        return state, guard, target, grant

    def _last_look(
        self,
        store: ProtocolPrLandingWindowStore,
        window_key: str,
        marked_version: int,
        execution: str,
        setting: ModelPrLandingWindowSetting,
        target: ModelPrLandingWindowTarget,
        grant: ModelPrLandingWindowGrant,
    ) -> EnumPrLandingWindowRefusal | None:
        """Setting, exact grant and the marked row, read once more after the mark."""
        reasons = EnumPrLandingWindowRefusal
        try:
            current = self._setting_for_merge()()
        except Exception:
            _log.exception("the landing_window setting cannot be read")
            return reasons.SETTING_UNREADABLE
        if current is None or not current.active:
            return reasons.WRITE_OUTSIDE_WINDOW
        if current != setting:
            return reasons.ADMISSION_CHANGED
        try:
            found, why = _one_grant(
                store,
                grant.window_number,
                target,
                datetime.fromtimestamp(self._clock(), UTC),
            )
            stored = store.load(window_key)
        except Exception:
            _log.exception("the window store cannot be read")
            return reasons.STORE_UNREADABLE
        if found is None:
            return why
        if found != grant:
            return reasons.ADMISSION_CHANGED
        row = _parse_window_row(stored.payload)
        if (
            row is None
            or stored.version != marked_version
            or row.execution_id != execution
            or row.state is not EnumPrLandingWindowState.MAY_BE_SENT
        ):
            return reasons.MARK_LOST
        return None

    def _goal_verdict(self, payload: str, command: ModelPrLandingGithubRequest) -> str:
        """The goal judgment on this workflow row for this head, judged now."""
        config = load_contract_config()
        if config.goal_fact_max_age is None:
            return "not_required"
        judged = decide_goal(
            decode_row(payload).goal,
            command.required_head_sha(),
            repository=command.repository,
            pr_number=command.pr_number,
            now=datetime.fromtimestamp(self._clock(), UTC),
            max_age=config.goal_fact_max_age,
        )
        return "admitted" if judged.withheld is None else judged.withheld.value

    async def _window_admission(
        self,
        command: ModelPrLandingGithubRequest,
        state: ModelGithubPrStateFact,
        base_sha: str,
    ) -> tuple[ModelPrLandingWindowAdmission, int]:
        """The admission facts read now, and the workflow row version they rest on."""
        config = load_contract_config()
        gate = config.gate_facts
        if gate is None:
            raise ValueError("the admission facts have no source")
        head = command.required_head_sha()
        started = datetime.fromtimestamp(self._clock(), UTC)
        read = (command.repository, command.pr_number, head, started)
        facts = await self._gate_facts_factory(gate).read(*read)
        stored = await self._load_landing(
            landing_key(command.repository, command.pr_number)
        )
        pending = await self._command_pending(command, state)
        now = datetime.fromtimestamp(self._clock(), UTC)
        if stored is None or not facts.matches_read(*read):
            raise ValueError("the admission facts do not belong to this read")
        decision = decide_gate(
            facts,
            now=now,
            lab_proof_required=True,
            ledger_freshness_bound=gate.ledger_freshness_bound,
        )
        holds = (
            None
            if decision.withheld is not None
            and decision.withheld.value == "ledger_holds_unknown"
            else decision.hold_ids
        )
        proof = next(
            (p.head_sha for p in facts.lab_passes if p.ref == decision.lab_pass_ref),
            "",
        )
        goal = self._goal_verdict(stored[0], command)
        return (
            ModelPrLandingWindowAdmission(
                head_sha=state.head_sha,
                base_ref=state.base_ref,
                base_sha=base_sha,
                dispatch_pending=pending.refusal is None,
                goal_verdict=goal,
                holds=holds,
                kill_switch=config.arm_policy.kill_switch,
                mode=config.mutation_mode(command.repository, command.operation).value,
                proof_head_sha=proof,
            ),
            stored[1],
        )

    async def _send_window_merge(
        self, exchange: _Exchange, state: ModelGithubPrMergeStateFact
    ) -> str | None:
        """Send the one squash; the merge commit only when the change is shown merged."""
        command = exchange.command
        head = command.required_head_sha()
        try:
            response = await exchange.send(
                window_merge_at_head_request(state.pr_node_id, head)
            )
        except Exception:
            # After the mark every failure is uncertain, whatever its kind.
            _log.warning("the window's merge got no usable answer", exc_info=True)
            response = None
        if response is not None:
            commit = _merge_commit_of_answer(response.body, command.pr_number)
            if commit is not None:
                return commit
        # One independent read; it is never a second request to merge.
        try:
            read = await exchange.send(
                pull_request_request(command.repository, command.pr_number, etag=None)
            )
        except Exception:
            return None
        body = read.body if isinstance(read.body, dict) else {}
        pr_head = body.get("head")
        oid = body.get("merge_commit_sha")
        if (
            body.get("number") == command.pr_number
            and body.get("merged") is True
            and isinstance(pr_head, dict)
            and pr_head.get("sha") == head
            and isinstance(oid, str)
            and _FULL_OID.fullmatch(oid)
        ):
            return oid
        return None

    async def _live_transport(self) -> UrllibGithubLandingTransport:
        ref = contract_secret_ref(_CONTRACT_PATH, _SECRET_NAME)
        # env_var_fallback (OMN-14452): the lane resolver does not serve the
        # GitHub token from the store; the literal container env var does.
        secret = await resolve_api_key_async(ref, env_var_fallback=ref)
        if secret is None:
            raise RuntimeError(
                f"api_key_ref {ref!r} resolved to None; set it in the secret store"
            )
        return UrllibGithubLandingTransport(secret)

    async def _run(self, exchange: _Exchange) -> ModelPrLandingGithubCompleted:
        op = exchange.command.operation
        if op is EnumPrLandingGithubOperation.RERUN_RUNS:
            return await self._rerun_runs(exchange)
        if op is EnumPrLandingGithubOperation.READ_HEAD_CHECKS:
            return await self._read_head_checks(exchange)
        if op is EnumPrLandingGithubOperation.READ_PR_STATE:
            return await self._read_pr_state(exchange)
        if op in (
            EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
            EnumPrLandingGithubOperation.ENQUEUE,
        ):
            return await self._arm_or_enqueue(exchange)
        # update_branch, disarm and the post-decision writes (close with its comment,
        # comment, retarget, the job and check-copy re-runs): the planned requests in order.
        for planned in exchange.command.to_http_requests():
            await self._send_write(exchange, planned)
        return exchange.completed()

    # --- operations -----------------------------------------------------------

    async def _rerun_runs(self, exchange: _Exchange) -> ModelPrLandingGithubCompleted:
        command = exchange.command
        for planned in command.to_http_requests():
            await self._send_write(exchange, planned)
        started: list[ModelGithubRunAttempt] = []
        for run_id in command.run_ids:
            attempt: int | None = None
            try:
                response = await exchange.send(
                    workflow_run_request(command.repository, run_id)
                )
            except _RefusedError as refused:
                # The re-run was accepted; only the read-back failed.
                _log.warning(
                    "re-run read-back failed for run %s: %s",
                    run_id,
                    refused.failed.detail,
                )
            else:
                value = (response.body or {}).get("run_attempt")
                attempt = value if isinstance(value, int) and value >= 1 else None
            started.append(ModelGithubRunAttempt(run_id=run_id, run_attempt=attempt))
        return exchange.completed(started_attempts=tuple(started))

    async def _read_pr_state(
        self, exchange: _Exchange
    ) -> ModelPrLandingGithubCompleted:
        command = exchange.command
        (planned,) = command.to_http_requests()
        response = await exchange.send(planned)
        etag = response.header("etag") or command.etag
        if response.status == 304:
            return exchange.completed(not_modified=True, etag=etag)
        try:
            state = ModelGithubPrMergeStateFact.from_rest_pull(response.body)
        except (GithubPrStateParseError, ValueError) as exc:
            raise exchange.failed(
                EnumPrLandingGithubFailureReason.VALIDATION_FAILED,
                f"unreadable pull request response: {exc}",
                http_status=response.status,
            ) from None
        return exchange.completed(etag=etag, pr_state=state)

    async def _read_head_checks(
        self, exchange: _Exchange
    ) -> ModelPrLandingGithubCompleted:
        command = exchange.command
        head_sha = command.required_head_sha()
        (first,) = command.to_http_requests()
        response = await exchange.send(first)
        etag = response.header("etag") or command.etag
        if response.status == 304:
            return exchange.completed(not_modified=True, etag=etag)
        facts = list(self._check_runs(exchange, response))
        page_len = len(facts)
        page = 1
        while page_len == LIST_PAGE_SIZE and page < _MAX_PAGES:
            page += 1
            more = await exchange.send(
                head_check_runs_request(command.repository, head_sha, page=page)
            )
            page_facts = self._check_runs(exchange, more)
            facts.extend(page_facts)
            page_len = len(page_facts)
        attempts: dict[int, int] = {}
        failed_runs = sorted({f.run_id for f in facts if f.failed and f.run_id})
        for run_id in failed_runs:
            attempts.update(await self._job_attempts(exchange, run_id))
        with_attempts = tuple(
            f.model_copy(update={"run_attempt": attempts[f.check_run_id]})
            if f.check_run_id in attempts
            else f
            for f in facts
        )
        required: tuple[str, ...] | None = None
        if command.base_ref is not None:
            required = await self._required_contexts(exchange, command.base_ref)
        if not self._publish_check_start:
            with_attempts = tuple(
                fact.model_copy(update={"started_at": None})
                if fact.started_at is not None
                else fact
                for fact in with_attempts
            )
        return exchange.completed(
            etag=etag, check_runs=with_attempts, required_contexts=required
        )

    async def _required_contexts(
        self, exchange: _Exchange, base_ref: str
    ) -> tuple[str, ...]:
        """The base branch's required status contexts: classic protection plus rulesets."""
        repository = exchange.command.repository
        branch = await exchange.send(branch_request(repository, base_ref))
        rules = await exchange.send(branch_rules_request(repository, base_ref))
        try:
            contexts = required_contexts_from_branch_body(branch.body)
            contexts |= required_contexts_from_rules_body(rules.body)
        except ValueError as exc:
            raise exchange.failed(
                EnumPrLandingGithubFailureReason.VALIDATION_FAILED,
                f"unreadable required contexts of {base_ref}: {exc}",
                http_status=rules.status,
            ) from None
        return tuple(sorted(contexts))

    def _check_runs(
        self, exchange: _Exchange, response: ModelGithubHttpResponse
    ) -> tuple[ModelGithubCheckRunFact, ...]:
        try:
            return ModelGithubCheckRunFact.from_check_runs_body(response.body)
        except (KeyError, TypeError, ValueError) as exc:
            raise exchange.failed(
                EnumPrLandingGithubFailureReason.VALIDATION_FAILED,
                f"unreadable check-runs response: {exc}",
                http_status=response.status,
            ) from None

    async def _job_attempts(self, exchange: _Exchange, run_id: int) -> dict[int, int]:
        repository = exchange.command.repository
        attempts: dict[int, int] = {}
        for page in range(1, _MAX_PAGES + 1):
            response = await exchange.send(
                run_jobs_request(repository, run_id, page=page)
            )
            try:
                page_attempts = job_attempts_from_jobs_body(response.body)
            except ValueError as exc:
                raise exchange.failed(
                    EnumPrLandingGithubFailureReason.VALIDATION_FAILED,
                    f"unreadable jobs response for run {run_id}: {exc}",
                    http_status=response.status,
                ) from None
            attempts.update(page_attempts)
            if len(page_attempts) < LIST_PAGE_SIZE:
                break
        return attempts

    async def _refuse_moved_base(
        self, exchange: _Exchange, state: ModelGithubPrMergeStateFact
    ) -> None:
        """Refuse an arm or enqueue whose frozen base moved since it was decided."""
        command = exchange.command
        if command.frozen_base_ref is None and command.frozen_base_sha is None:
            return
        live_sha: str | None = None
        if command.frozen_base_sha is not None:
            response = await exchange.send(
                branch_request(command.repository, state.base_ref)
            )
            body = response.body
            commit = body.get("commit") if isinstance(body, dict) else None
            value = commit.get("sha") if isinstance(commit, dict) else None
            live_sha = value if isinstance(value, str) else None
        moved = ModelLandingFrozenTriple(
            base_ref=command.frozen_base_ref,
            base_sha=command.frozen_base_sha,
            head_sha=command.required_head_sha(),
        ).moved_members(state.base_ref, live_sha, state.head_sha)
        if moved:
            raise exchange.failed(
                EnumPrLandingGithubFailureReason.BASE_MOVED,
                f"frozen triple moved: {', '.join(moved)}",
                pr_state=state,
            )

    async def _arm_or_enqueue(
        self, exchange: _Exchange
    ) -> ModelPrLandingGithubCompleted:
        command = exchange.command
        policy_read, mutation = command.to_http_requests()
        response = await exchange.send(policy_read)
        try:
            state = ModelGithubPrMergeStateFact.from_policy_read(response.body)
        except (GithubPrStateParseError, ValueError) as exc:
            raise exchange.failed(
                EnumPrLandingGithubFailureReason.VALIDATION_FAILED,
                f"unreadable landing policy read: {exc}",
                http_status=response.status,
            ) from None
        refusal = _arm_refusal(command, state)
        if refusal is not None:
            reason, detail = refusal
            raise exchange.failed(reason, detail, pr_state=state)
        await self._refuse_moved_base(exchange, state)
        if (
            command.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
            and state.auto_merge_armed
        ):
            # Already armed at the expected head (another arm path placed it):
            # the arm holds, so the mutation is not sent again (OMN-20866).
            return exchange.completed(pr_state=state)
        if command.operation is EnumPrLandingGithubOperation.ENQUEUE and (
            state.in_merge_queue or state.auto_merge_armed
        ):
            # Already queued, or armed so GitHub queues it when its required
            # checks pass (auto-merge.yml's path): the enqueue holds, so the
            # mutation is not sent again (OMN-20866).
            return exchange.completed(pr_state=state)
        if (
            command.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
            and state.mergeable_state in _MERGEABLE_NOW
        ):
            # GitHub refuses to arm a PR it would merge now: merge it at the
            # expected head instead of leaving it green and unarmed (OMN-20866).
            mutation = merge_at_head_request(
                state.pr_node_id, command.merge_method, command.required_head_sha()
            )
        # A recovered command can predate a HOLD. Reconcile already-applied
        # operations above, then authorize the exact head immediately before I/O.
        exchange.refuse_under_floor(mutation)
        window_closed: list[EnumPrLandingWindowRefusal] = []

        async def pending_unless_window() -> PendingAnswer:
            # Asked here so that nothing is read between the last goal read and
            # the send; a window switched on during the reads still refuses.
            closed = await self._window_closes()
            if closed is not None:
                window_closed.append(closed)
                return PendingAnswer(command=command, refusal="window_closed")
            return await self._command_pending(command, state)

        refusal_code, holds_read = await mutation_refusal(
            command.repository,
            command.pr_number,
            command.required_head_sha(),
            clock=self._clock,
            operation=command.operation,
            base_ref=state.base_ref,
            reader_factory=self._gate_facts_factory,
            command_pending=pending_unless_window,
            title=state.title,
            labels=state.labels,
        )
        if window_closed:
            raise _RefusedError(self._window_refused(command, window_closed[0]))
        if refusal_code is not None:
            raise exchange.failed(
                EnumPrLandingGithubFailureReason.GATE_WITHHELD,
                refusal_code,
                pr_state=state,
            )
        await exchange.send(mutation, floor_checked=True)
        return exchange.completed(pr_state=state, holds_without_force=holds_read)


def _arm_refusal(
    command: ModelPrLandingGithubRequest, state: ModelGithubPrStateFact
) -> tuple[EnumPrLandingGithubFailureReason, str] | None:
    """Why an arm or enqueue must not be sent, judged on its own read, or None."""
    reasons = EnumPrLandingGithubFailureReason
    if state.pr_number != command.pr_number:
        return reasons.VALIDATION_FAILED, "policy read returned a different PR"
    if state.merged or state.state != "open":
        merged = "merged" if state.merged else "closed"
        return reasons.PR_NOT_OPEN, f"the PR is {merged}"
    expected = command.required_head_sha()
    if state.head_sha != expected:
        return (
            reasons.HEAD_MOVED,
            f"head is {state.head_sha}, the command expected {expected}",
        )
    if state.draft:
        return reasons.DRAFT, "the PR is a draft"
    if state.pr_node_id != command.pr_node_id:
        return (
            reasons.VALIDATION_FAILED,
            f"pr_node_id {command.pr_node_id} is not the PR's id {state.pr_node_id}",
        )
    if command.operation is EnumPrLandingGithubOperation.ENQUEUE:
        if not state.merge_queue_enabled:
            return (
                reasons.MERGE_QUEUE_NOT_ENABLED,
                f"base branch {state.base_ref} has no merge queue",
            )
        return None
    if not state.auto_merge_allowed:
        return (
            reasons.AUTO_MERGE_NOT_ALLOWED,
            "the repository does not allow auto-merge",
        )
    if state.merge_queue_enabled:
        return (
            reasons.MERGE_QUEUE_REQUIRED,
            f"base branch {state.base_ref} has a merge queue; the policy is enqueue",
        )
    return None


__all__: list[str] = [
    "HandlerPrLandingGithubEffect",
    "admission_holds",
    "grant_matches",
    "read_window_setting",
    "window_allows",
    "window_step",
]
