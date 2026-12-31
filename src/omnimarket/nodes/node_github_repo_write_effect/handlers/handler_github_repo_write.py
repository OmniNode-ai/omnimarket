# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_github_repo_write_effect (OMN-20912).

One typed write command in, one typed completed or failed result out. Every
GitHub call goes through the shared landing transport
(``omnimarket.github_landing``), the send path node_pr_landing_github_effect
uses; no ``gh`` subprocess.

Rules this handler enforces:

- **Mode from the contract.** ``write_config`` names the mode per repository
  and per owner; a repository row wins over its owner's row, and a repository
  named by neither takes the default (dry_run). dry_run returns the
  requests the write would send and sends nothing. A request may force
  dry_run; it can never force enforce.
- **Quota floor.** The landing effect's rule, read from this contract's
  ``quota_floor``: every response's ``x-ratelimit-*`` headers become a reading
  per resource, and a call whose resource's last reading is under the floor,
  inside that reading's window, is refused with ``quota_floor`` before it is
  sent.
- **Expected head.** pr_edit, pr_ready, pr_close and pr_review_post read the PR first and
  refuse with ``head_moved`` when its head is not the expected one; pr_create
  and workflow_dispatch check the branch tip when given an expected head, and
  pr_comment and pr_thread_reply check the PR's head when given one. No
  mutation follows.
- **Idempotency.** A retried command with the same idempotency key returns the
  first result marked ``replayed`` and sends nothing; a key reused with
  different request content is refused with ``idempotency_key_conflict``,
  naming the fields that differ, never their values. Only the call-context
  fields (correlation id, dry_run, the asking lane and run, the expected head,
  the lease, the claim and the claims directory) may differ between retries.
  Across restarts GitHub
  itself is the record: pr_create finds an open PR for the head, pr_comment
  finds a comment carrying the key, pr_thread_reply finds a review comment
  carrying the key, pr_review_post finds a review carrying the key,
  pr_ready and pr_close find the PR already
  in the asked-for state. workflow_dispatch has no GitHub-side record, so only
  the in-process record guards a retry. check_run_create likewise only has
  the in-process record; a restart can create another check run.
- **Commit status.** commit_status_create posts one commit status (context
  fable-review-gate, state success or failure, the verdict link) to
  /statuses/{sha}; the request model refuses another context or state and an
  empty or short sha before any call. Like check_run_create it keeps only the
  in-process replay record.
- **Required contexts.** required_context_apply adds one required status-check
  context to a branch's protection with an add-only POST to its ``contexts`` endpoint (the
  checks already required are never rewritten), only for a (repository, branch, context)
  the overlay's ``required_contexts`` names; anything else or an unreadable overlay
  is refused ``required_context_not_allowed`` before any GitHub call, in either mode.
- **Allowed labels.** pr_label adds and removes labels on a pull request, pinned to
  the expected head like pr_edit. Every label must be in the ``allowed_labels`` set of
  the node's overlay (``overlay.py``); one that is not, or an overlay that cannot be
  read, is refused ``label_not_allowed`` before any GitHub call, in either mode. A label
  already in the asked-for state is not sent again and the result is ``replayed``.
- **Repository variables.** repo_variable_set and repo_variable_get read and write
  GitHub Actions repository variables, never secrets. The allowed names and the file
  each value is read from are overlay values (``repo_variables`` in ``overlay.py``);
  the value is never on the request. A name the overlay does not allow, a source
  that cannot be read (set only; get reports ``variable_in_sync`` as None), or a
  name or value carrying a refuse marker is refused before any GitHub call, in
  either mode, and only the /actions/variables endpoints are called.
- **Organization secrets.** org_secret_set sets one organization Actions secret from
  the secret store. The allowed (organization, name) pairs, their visibility and the
  store reference each value is read under are overlay values (``org_secret_sets`` in
  ``overlay.py``); the value is never on the request, a result, an event or a log, and
  the result records the PUT with the sealed value withheld. A name the overlay does
  not allow is refused ``org_secret_not_allowed`` before any store read or GitHub call,
  in either mode. The ``repo_variables`` path above is unchanged and still refuses a secret.
- **Runners.** runner_list pages a self-hosted runner organization's registrations
  and answers with every one of them; runner_remove deletes one offline, idle
  runner by name. The organizations and runner names a lane may act on are only
  the overlay's ``runner_removals`` entries (``overlay.py``); anything else, an
  absent overlay or an absent ``runner_removals`` is refused ``runner_not_allowed``
  before any GitHub call, in either mode, and only the /actions/runners endpoints
  are called. A runner that is online or busy is refused ``runner_online`` with no
  DELETE; a name GitHub does not register answers completed ``replayed`` with
  ``runner_removed`` false. Like a variable, a runner is read back from GitHub on
  every call, so runner operations keep no idempotency record.
- **Runner group members.** runner_group_member_add moves one named runner into a
  runner group and reads the members back; runner_group_member_list reads them. A
  move is served only for a ``runner_group_moves`` entry, a list only for a
  ``runner_group_reads`` pair. A runner already in the group answers completed
  ``replayed`` with no PUT; a read back without the runner is refused.
- **Claim.** pr_close is refused with ``claim_not_held`` unless the requesting
  lane and run hold a live claim on the PR in node_pr_claim_registry_effect.
  The claim is checked in dry_run too, since it needs no GitHub call.
- **Draft and ready (OMN-28340).** pr_create opens a draft for every requester but a
  declared automation (``ready_right.automations``), whatever it asked. pr_ready, and
  pr_edit with draft false, are refused ``ready_not_allowed`` before any GitHub call,
  in either mode, unless the requesting lane matches ``ready_right.lanes``.
- **Lease fence (OMN-21425).** A command carrying a lease is refused before any
  GitHub call, in either mode, unless the fence port answers ok: stale is
  lease_fence_stale, expired is lease_expired, unknown, a port error or no port
  is lease_unreadable. A lease whose expires_at is closer than the contract's
  descriptor.timeout_ms is refused lease_expired without asking. A command
  with no lease is not fenced.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import difflib
import hashlib
import hmac
import json
import logging
import os
import re
import time
import tomllib
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path
from urllib.parse import quote

import yaml
from omnibase_infra.adapters.project_tracker.linear_graphql_project_tracker_adapter import (
    AdapterLinearGraphQLProjectTracker,
)
from pydantic import SecretStr

from omnimarket.events.pr_landing_github.model_github_quota_reading import (
    ModelGithubQuotaHeadersMissingError,
    ModelGithubQuotaReading,
)
from omnimarket.github_app_auth import (
    GitHubAppCredentialMissingError,
    GitHubAppIdentityError,
)
from omnimarket.github_landing.github_landing_requests import (
    LIST_PAGE_SIZE,
    convert_to_draft_request,
    create_issue_comment_request,
    create_pull_request_request,
    create_review_comment_reply_request,
    edit_pull_request_request,
    git_commit_request,
    git_ref_request,
    issue_comments_request,
    mark_ready_request,
    next_page_request,
    open_pulls_for_head_request,
    pull_request_request,
    review_comments_request,
    split_repository,
    workflow_dispatch_request,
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
from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    GithubCredential,
    github_credential_async,
)
from omnimarket.handlers.github_quota_readings import GithubQuotaReadings
from omnimarket.handlers.handler_lane_write_identity import (
    ModelLaneWriteIdentity,
    assert_github_token_is_actor,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    pinned_overlay_root,
)
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.inference.secret_store_resolver import resolve_api_key_async
from omnimarket.models.lab_host_names import LAB_HOSTS
from omnimarket.models.model_github_quota_floor import ModelGithubQuotaFloor
from omnimarket.nodes.contract_topics import contract_secret_ref
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    CALLER_WORKFLOW_PATH,
    M4_REPOSITORIES,
    cited_tickets,
    contract_prerequisite,
)
from omnimarket.nodes.node_dod_verify.services.occ_replay import (
    OCC_WRITER_AUTHORS,
    classify_writer_app_exemption,
)
from omnimarket.nodes.node_dod_verify.services.standard_ticket_contract import (
    load_parent_tickets,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_pr_claim_lookup import (
    HandlerPrClaimLookup,
    carried_claim_refusal,
    registry_claim_refusal,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    MAX_VARIABLE_CHARS,
    EnumRepoWriteFenceStatus,
    EnumRepoWriteMode,
    EnumRepoWriteOperation,
    EnumRepoWriteRefusal,
    ModelRepoWriteCompleted,
    ModelRepoWriteConfig,
    ModelRepoWriteFailed,
    ModelRepoWriteLabParity,
    ModelRepoWriteReadyRight,
    ModelRepoWriteRequest,
    ModelRepoWriteRunner,
    ModelRepoWriteRunnerGroup,
)
from omnimarket.nodes.node_github_repo_write_effect.overlay import (
    NODE_NAME,
    ModelRepoSecretSetEntry,
    ModelRepoWriteOverlay,
    load_overlay,
)
from omnimarket.nodes.node_github_repo_write_effect.protocols import (
    ProtocolGithubRepoWriteTransport,
    ProtocolLeaseFence,
    ProtocolPrClaimLookup,
)
from omnimarket.nodes.node_github_repo_write_effect.services.commit_status import (
    commit_status_request,
)
from omnimarket.nodes.node_github_repo_write_effect.services.lab_parity import (
    compare_request,
    manifest_request,
    missing_statements,
    pr_files_request,
    required_statements,
    supply_statements,
)
from omnimarket.nodes.node_github_repo_write_effect.services.org_secret import (
    ModelOrgSecretPlan,
    OrgSecretReader,
    OrgSecretSourceError,
    apply_org_secret,
    org_secret_plan,
    org_secret_value_digest,
    planned_org_secret_requests,
    planned_repo_secret_requests,
    read_org_secret_value,
    repo_secret_plan,
)
from omnimarket.nodes.node_github_repo_write_effect.services.pr_label import (
    add_labels_request,
    remove_label_request,
)
from omnimarket.nodes.node_github_repo_write_effect.services.pr_review_post import (
    create_pull_request_review_request,
    pull_request_reviews_request,
)
from omnimarket.nodes.node_github_repo_write_effect.services.pr_thread_resolve import (
    IDEMPOTENCY_MARKER_PREFIX,
    THREAD_SCAN_PAGES,
    dict_at,
    has_fix_reply,
    resolve_review_thread_request,
    thread_nodes,
    threads_page_request,
)
from omnimarket.nodes.node_github_repo_write_effect.services.repo_variable import (
    create_variable_request,
    get_variable_request,
    inline_variable_value,
    read_variable_source_value,
    update_variable_request,
    variable_digest,
)
from omnimarket.nodes.node_github_repo_write_effect.services.required_context import (
    add_required_context_request,
    read_required_checks_request,
)
from omnimarket.nodes.node_github_repo_write_effect.services.runner_registration import (
    add_runner_to_group_request,
    delete_runner_request,
    get_runner_group_request,
    list_runner_group_repositories_request,
    list_runner_group_runners_request,
    list_runners_request,
)
from omnimarket.occ_content_probe import (
    DEPENDENCY_LOCK_BASENAMES,
    DEPENDENCY_MANIFEST_BASENAMES,
    PLUGIN_MANIFEST_BASENAMES,
    PLUGIN_MANIFEST_DIR,
    classify_dependency_pin_only,
)

_log = logging.getLogger(__name__)
_CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
# The contract's own declaration of who may mark ready (OMN-28340).
_CONTRACT = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
_READY_RIGHT = ModelRepoWriteReadyRight.model_validate(_CONTRACT["ready_right"])
_RELEASE_TICKET: str = _CONTRACT["evidence_diff"]["release_ticket"]
_COMPOSE_PATH_SHA256: str = _CONTRACT["evidence_diff"]["runner_compose_path_sha256"]
_SECRET_NAME = "GITHUB_TOKEN"
_CLAIMS_DIR_ENV = "ONEX_PR_CLAIMS_DIR"
# How many completed writes the in-process idempotency record keeps.
_IDEMPOTENCY_RECORD_SIZE = 4096
# The request fields that say who is asking and under which guard-rails, not
# what is written: a retry may differ in them and still be the same write, so
# the idempotency record's per-field digests leave them out.
_CALL_CONTEXT_FIELDS: tuple[str, ...] = (
    "correlation_id",
    "dry_run",
    "requested_by_run",
    "requested_by_lane",
    "expected_head_sha",
    "lease",
    "claim",
    "claims_dir",
)
# Comment pages scanned for an idempotency marker (300 comments), for the
# conversation comments, review comments and reviews of the comment/review writes.
_MARKER_SCAN_PAGES = 3
# The per_page the runner list requests name; a shorter page ends the paging.
_RUNNERS_PAGE_SIZE = 100
# A planned node id in dry_run: the real one is read from the PR first.
_PLANNED_NODE_ID = "<node id read from the pull request>"

Result = ModelRepoWriteCompleted | ModelRepoWriteFailed


def idempotency_marker(key: str) -> str:
    """The hidden line a comment or review carries so a retry can find it."""
    return f"{IDEMPOTENCY_MARKER_PREFIX}{key} -->"


def _request_digests(request: ModelRepoWriteRequest) -> dict[str, str]:
    """One digest per request field, naming the write, not how it was asked.

    The call-context fields are left out (see ``_CALL_CONTEXT_FIELDS``); a
    digest, never the value, is kept, because a body can be private.
    """
    fields = request.model_dump(mode="json", exclude=set(_CALL_CONTEXT_FIELDS))
    return {
        name: hashlib.sha256(
            json.dumps(value, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        for name, value in fields.items()
    }


def _resource_of(request: ModelGithubHttpRequest) -> str:
    return "graphql" if request.path == GITHUB_GRAPHQL_PATH else "core"


def _str_at(body: dict[str, object] | None, *path: str) -> str | None:
    node: object = body
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node if isinstance(node, str) else None


def _int_at(body: dict[str, object] | None, key: str) -> int | None:
    value = (body or {}).get(key)
    return value if isinstance(value, int) else None


@dataclass(frozen=True)
class _VariablePlan:
    """The value a repo_variable write acts on, from the overlay's declared source.

    ``source_value`` is None when that file could not be read: repo_variable_get
    still reads GitHub and reports ``variable_in_sync`` as None, while
    repo_variable_set was refused before any call.
    """

    value: str
    source_value: str | None


class _RefusedError(Exception):
    """Internal: carries the typed failure out of a multi-request operation."""

    def __init__(self, failed: ModelRepoWriteFailed) -> None:
        super().__init__(failed.detail)
        self.failed = failed


class _Run:
    """One command's exchange: the requests it sent, their statuses, its quota."""

    def __init__(
        self,
        handler: HandlerGithubRepoWriteEffect,
        command: ModelRepoWriteRequest,
        transport: ProtocolGithubRepoWriteTransport,
        *,
        identity: str | None = None,
    ) -> None:
        self._handler = handler
        self.command = command
        self._transport = transport
        # The credential label the quota readings of this run are kept under
        # (OMN-27927): the App's name, or the personal token's ref.
        self.identity = handler.identity if identity is None else identity
        self.sent: list[ModelGithubHttpRequest] = []
        self.statuses: list[int] = []
        self.quota: ModelGithubQuotaReading | None = None
        self.variable_plan: _VariablePlan | None = None
        self.lab_parity_manifest = handler.lab_parity_manifest
        self.lab_parity_limits = handler.lab_parity_limits
        self.opens_draft = handler.opens_draft
        self.org_secret_plan: ModelOrgSecretPlan | None = None
        # Keyed digest of the value this run sealed (never the value).
        self.org_secret_digest: str | None = None
        self.handler_org_secret_salt = handler.org_secret_salt

    def refused(
        self,
        reason: EnumRepoWriteRefusal,
        detail: str,
        *,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
        quota: ModelGithubQuotaReading | None = None,
    ) -> _RefusedError:
        c = self.command
        return _RefusedError(
            ModelRepoWriteFailed(
                correlation_id=c.correlation_id,
                operation=c.operation,
                repo=c.repo,
                mode=EnumRepoWriteMode.ENFORCE,
                idempotency_key=c.idempotency_key,
                requested_by_lane=c.requested_by_lane,
                pr_number=c.pr_number,
                requests=tuple(self.sent),
                http_statuses=tuple(self.statuses),
                quota=quota if quota is not None else self.quota,
                reason=reason,
                detail=detail or reason.value,
                http_status=http_status,
                retry_after_seconds=retry_after_seconds,
            )
        )

    def completed(
        self,
        *,
        pr_number: int | None = None,
        replayed: bool = False,
        html_url: str | None = None,
        head_sha: str | None = None,
        comment_id: int | None = None,
        review_id: int | None = None,
        check_run_id: int | None = None,
        commit_status_id: int | None = None,
        required_context_applied: bool | None = None,
        variable_name: str | None = None,
        variable_value: str | None = None,
        variable_digest: str | None = None,
        variable_in_sync: bool | None = None,
        runners: tuple[ModelRepoWriteRunner, ...] | None = None,
        runner_group: ModelRepoWriteRunnerGroup | None = None,
        runner_group_members: tuple[ModelRepoWriteRunner, ...] | None = None,
        runner_moved: bool | None = None,
        runner_name: str | None = None,
        runner_removed: bool | None = None,
        secret_name: str | None = None,
        secret_key_id: str | None = None,
        secret_updated_at: str | None = None,
        notes: tuple[str, ...] = (),
    ) -> ModelRepoWriteCompleted:
        c = self.command
        return ModelRepoWriteCompleted(
            correlation_id=c.correlation_id,
            operation=c.operation,
            repo=c.repo,
            mode=EnumRepoWriteMode.ENFORCE,
            idempotency_key=c.idempotency_key,
            requested_by_lane=c.requested_by_lane,
            pr_number=pr_number if pr_number is not None else c.pr_number,
            requests=tuple(self.sent),
            http_statuses=tuple(self.statuses),
            quota=self.quota,
            replayed=replayed,
            html_url=html_url,
            head_sha=head_sha,
            comment_id=comment_id,
            review_id=review_id,
            check_run_id=check_run_id,
            commit_status_id=commit_status_id,
            required_context_applied=required_context_applied,
            variable_name=variable_name,
            variable_value=variable_value,
            variable_digest=variable_digest,
            variable_in_sync=variable_in_sync,
            runners=runners,
            runner_group=runner_group,
            runner_group_members=runner_group_members,
            runner_moved=runner_moved,
            runner_name=runner_name,
            runner_removed=runner_removed,
            secret_name=secret_name,
            secret_key_id=secret_key_id,
            secret_updated_at=secret_updated_at,
            notes=notes,
        )

    async def send(
        self,
        request: ModelGithubHttpRequest,
        *,
        allow_not_found: bool = False,
        recorded: ModelGithubHttpRequest | None = None,
    ) -> ModelGithubHttpResponse:
        """Send one request; raise :class:`_RefusedError` with the typed failure."""
        resource = _resource_of(request)
        floor_reading = self._handler.floor_refusal(resource, self.identity)
        if floor_reading is not None:
            raise self.refused(
                EnumRepoWriteRefusal.QUOTA_FLOOR,
                (
                    f"{resource} remaining {floor_reading.remaining} is under the "
                    f"contract floor until {floor_reading.reset}; no call made"
                ),
                quota=floor_reading,
            )
        try:
            response = await self._transport.send(request)
        except (GithubLandingTransportError, OSError) as exc:
            raise self.refused(EnumRepoWriteRefusal.TRANSPORT_ERROR, str(exc)) from None
        self.sent.append(recorded if recorded is not None else request)
        self.statuses.append(response.status)
        try:
            reading = ModelGithubQuotaReading.from_response_headers(
                response.headers, identity=self.identity
            )
        except ModelGithubQuotaHeadersMissingError:
            pass  # a response without quota headers keeps the last reading
        else:
            self.quota = reading
            self._handler.quota_readings.record(reading)
        errors = (response.body or {}).get("errors")
        if allow_not_found and response.status == 404:
            return response
        if 200 <= response.status < 300 and not errors:
            return response
        reason = (
            EnumRepoWriteRefusal.NOT_FOUND
            if response.status == 404
            else EnumRepoWriteRefusal.GITHUB_REFUSED
        )
        raise self.refused(
            reason,
            f"{request.method} {request.path}: {response.message()}",
            http_status=response.status,
            retry_after_seconds=response.retry_after_seconds(),
        )

    async def expect_pr_head(self) -> dict[str, object]:
        """Read the PR and refuse ``head_moved`` when its head is not the expected one."""
        c = self.command
        number = c.pr_number
        if number is None:  # defensive; the request validator enforces this
            raise ValueError("this operation requires pr_number")
        pr = (await self.send(pull_request_request(c.repo, number))).body or {}
        head = _str_at(pr, "head", "sha")
        if c.expected_head_sha is not None and head != c.expected_head_sha:
            raise self.refused(
                EnumRepoWriteRefusal.HEAD_MOVED,
                f"{c.repo}#{number} head is {head}, expected {c.expected_head_sha}; "
                "no mutation sent",
            )
        return pr

    async def expect_branch_tip(self, branch: str) -> None:
        """Refuse ``head_moved`` when ``branch``'s tip is not the expected head."""
        c = self.command
        if c.expected_head_sha is None:
            return
        ref = (await self.send(git_ref_request(c.repo, branch))).body or {}
        tip = _str_at(ref, "object", "sha")
        if tip != c.expected_head_sha:
            raise self.refused(
                EnumRepoWriteRefusal.HEAD_MOVED,
                f"{c.repo} {branch} tip is {tip}, expected {c.expected_head_sha}; "
                "no mutation sent",
            )


class HandlerGithubRepoWriteEffect:
    """EFFECT: run one PR authoring write against GitHub and report it typed.

    ``transport``, ``claim_lookup`` and ``fence_port`` are injected in tests
    (a recorded fake and stubs). Without a transport the handler builds the
    live urllib transport per call from the contract's ``github_identity`` choice:
    the writer App's cached installation token, or ``GITHUB_TOKEN`` for an
    operation the App has no permission for (OMN-27927).
    """

    def __init__(
        self,
        transport: ProtocolGithubRepoWriteTransport | None = None,
        *,
        claim_lookup: ProtocolPrClaimLookup | None = None,
        fence_port: ProtocolLeaseFence | None = None,
        deadline_seconds: float | None = None,
        runtime_claims_dir: str | None = None,
        quota_floor: ModelGithubQuotaFloor | None = None,
        config: ModelRepoWriteConfig | None = None,
        clock: Callable[[], float] = time.time,
        quota_readings: GithubQuotaReadings | None = None,
        overlay: ModelRepoWriteOverlay | None = None,
        variable_source_root: Path | None = None,
        org_secret_reader: OrgSecretReader | None = None,
    ) -> None:
        self._write_overlay = overlay
        self._org_secret_reader = org_secret_reader or read_org_secret_value
        # Keyed digests of the values the completed org_secret_set writes sealed,
        # by the same key as ``_done``. In process memory only; never logged.
        self.org_secret_salt = os.urandom(32)
        self._org_secret_digests: dict[tuple[str, str, str], str] = {}
        self._variable_source_root = variable_source_root
        self._transport = transport
        self._fence = fence_port
        if deadline_seconds is None:
            contract = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
            deadline_seconds = contract["descriptor"]["timeout_ms"] / 1000
        self._deadline = deadline_seconds
        self._claims = claim_lookup or HandlerPrClaimLookup()
        # The registry this runtime keeps, which the effect can read. The empty
        # string reads none; None takes $ONEX_PR_CLAIMS_DIR, as the CLI names it.
        self._runtime_claims_dir = (
            runtime_claims_dir
            if runtime_claims_dir is not None
            else os.environ.get(_CLAIMS_DIR_ENV)
        )
        self._floor = quota_floor or ModelGithubQuotaFloor.from_contract(_CONTRACT_PATH)
        self._config = config or ModelRepoWriteConfig.from_contract(_CONTRACT_PATH)
        self._clock = clock
        self.identity = contract_secret_ref(_CONTRACT_PATH, _SECRET_NAME)
        self.quota_readings = (
            GithubQuotaReadings() if quota_readings is None else quota_readings
        )
        self._done: OrderedDict[
            tuple[str, str, str], tuple[dict[str, str], ModelRepoWriteCompleted]
        ] = OrderedDict()

    def _variable_plan(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | _VariablePlan | None:
        """Plan a repo_variable_set/get write, refusing before any call when the
        overlay does not allow it.
        """
        if request.operation not in (
            EnumRepoWriteOperation.REPO_VARIABLE_SET,
            EnumRepoWriteOperation.REPO_VARIABLE_GET,
        ):
            return None
        is_set = request.operation is EnumRepoWriteOperation.REPO_VARIABLE_SET
        name = request.variable_name
        if name is None:  # defensive; the request validator enforces this
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.VARIABLE_NOT_ALLOWED,
                "repo_variable_set/get requires variable_name; no call made",
            )
        try:
            if self._write_overlay is None:
                self._write_overlay = load_overlay()
        except NodeOverlayError as exc:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.VARIABLE_NOT_ALLOWED,
                f"no repo_variables overlay is configured: {exc}",
            )
        overlay = self._write_overlay.repo_variables
        if overlay is None:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.VARIABLE_NOT_ALLOWED,
                f"variable {name} on {request.repo} is not in the node's "
                "repo_variables overlay; no call made",
            )
        lowered_name = name.lower()
        for marker in overlay.refuse_name_markers:
            if marker.lower() in lowered_name:
                return self._preflight_refusal(
                    request,
                    EnumRepoWriteRefusal.SECRET_REFUSED,
                    f"variable name {name} carries a refuse marker; no call made",
                )
        entry = next(
            (
                e
                for e in overlay.entries
                if e.repository.lower() == request.repo.lower() and e.name == name
            ),
            None,
        )
        if entry is None:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.VARIABLE_NOT_ALLOWED,
                f"variable {name} on {request.repo} is not in the node's "
                "repo_variables overlay; no call made",
            )
        try:
            if entry.value is not None:
                source_value = inline_variable_value(
                    entry.value, fmt=entry.format, max_chars=MAX_VARIABLE_CHARS
                )
            else:
                if entry.source is None:
                    raise ValueError("the entry names neither a source nor a value")
                root = self._variable_source_root or pinned_overlay_root(NODE_NAME)
                source_value = read_variable_source_value(
                    root,
                    entry.source,
                    fmt=entry.format,
                    select=entry.select,
                    name=entry.name,
                    repository=entry.repository,
                    max_chars=MAX_VARIABLE_CHARS,
                    allow_empty_list=entry.allow_empty_list,
                )
        except ValueError:
            # The declared source cannot be read: a set refuses before any
            # call, a get still reads GitHub and reports in_sync as None.
            if is_set:
                return self._preflight_refusal(
                    request,
                    EnumRepoWriteRefusal.VARIABLE_SOURCE_UNREADABLE,
                    f"the source for variable {name} on {request.repo} is "
                    "unreadable; no call made",
                )
            return _VariablePlan(value="", source_value=None)
        if not is_set:
            return _VariablePlan(value="", source_value=source_value)
        lowered_value = source_value.lower()
        for marker in overlay.refuse_value_markers:
            if marker.lower() in lowered_value:
                return self._preflight_refusal(
                    request,
                    EnumRepoWriteRefusal.SECRET_REFUSED,
                    f"the source value for variable {name} on {request.repo} "
                    "carries a refuse marker; no call made",
                )
        return _VariablePlan(value=source_value, source_value=source_value)

    def lab_parity_limits(self) -> ModelRepoWriteLabParity:
        """The contract's list limits; read only once a manifest path is known."""
        if self._config.lab_parity is None:
            raise ValueError("the write config declares no lab_parity limits")
        return self._config.lab_parity

    def lab_parity_manifest(self) -> tuple[str | None, str | None]:
        """The overlay's manifest path, and why none could be read."""
        if self._config.lab_parity is None:
            return None, "lab parity not checked: the config declares no list limits"
        try:
            if self._write_overlay is None:
                self._write_overlay = load_overlay()
        except NodeOverlayError as exc:
            return None, f"lab parity not checked: {exc}"
        parity = self._write_overlay.lab_parity
        return (None if parity is None else parity.manifest_path), None

    async def _org_secret_rotated(
        self, request: ModelRepoWriteRequest, key: tuple[str, str, str]
    ) -> bool:
        """Whether a replay of an org_secret_set must be written, not skipped.

        A recorded org_secret_set is replayed only while the store still holds the
        value it sealed: the store is read again and a keyed digest of the value is
        compared with the one recorded. A different digest means the value was
        rotated since, so the write goes through. A store that cannot give a value, a
        plan the overlay no longer allows or a missing digest also falls through, so
        the write path refuses with its own fixed text. Only the digest is compared;
        the value is dropped here and nothing is logged.
        """
        if request.operation not in (
            EnumRepoWriteOperation.ORG_SECRET_SET,
            EnumRepoWriteOperation.REPO_SECRET_SET,
        ):
            return False
        if request.dry_run:
            # A dry run is answered with its plan: comparing digests reads the store.
            return True
        recorded = self._org_secret_digests.get(key)
        plan = self._org_secret_plan(request)
        if recorded is None or not isinstance(plan, ModelOrgSecretPlan):
            return True
        try:
            stored = await self._org_secret_reader(plan.entry.secret_ref)
        except OrgSecretSourceError:
            return True
        if stored is None:
            return True
        current = org_secret_value_digest(
            self.org_secret_salt, plan.entry.name, stored.get_secret_value()
        )
        del stored
        return not hmac.compare_digest(current, recorded)

    def _org_secret_plan(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | ModelOrgSecretPlan | None:
        """Refuse a secret set the overlay does not list, before any store read or call."""
        if request.operation not in (
            EnumRepoWriteOperation.ORG_SECRET_SET,
            EnumRepoWriteOperation.REPO_SECRET_SET,
        ):
            return None
        name = request.secret_name or ""
        try:
            if self._write_overlay is None:
                self._write_overlay = load_overlay()
        except NodeOverlayError:
            self._write_overlay = None
        plan = (
            repo_secret_plan(self._write_overlay, request.repo, name)
            if request.operation is EnumRepoWriteOperation.REPO_SECRET_SET
            else org_secret_plan(self._write_overlay, request.repo, name)
        )
        if plan is not None:
            return plan
        if request.operation is EnumRepoWriteOperation.REPO_SECRET_SET:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.REPO_SECRET_NOT_ALLOWED,
                f"secret {name} of repository {request.repo} is not in the node's "
                "repo_secret_sets overlay; no store read and no call made",
            )
        return self._preflight_refusal(
            request,
            EnumRepoWriteRefusal.ORG_SECRET_NOT_ALLOWED,
            f"org secret {name} of {request.repo.partition('/')[0]} is not in the "
            "node's org_secret_sets overlay; no store read and no call made",
        )

    def _runner_preflight(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | None:
        """Refuse a runner write the overlay's ``runner_removals`` does not
        allow, before any call.

        The overlay is read the first time a runner operation needs it, so no
        other operation depends on it. The organization is the owner part of
        the request's repository: a runner_list is served when at least one
        entry names that organization (case-insensitively), a runner_remove
        only when (organization, runner_name) is an entry.
        """
        if request.operation not in (
            EnumRepoWriteOperation.RUNNER_LIST,
            EnumRepoWriteOperation.RUNNER_REMOVE,
            EnumRepoWriteOperation.RUNNER_GROUP_GET,
            EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_ADD,
            EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_LIST,
        ):
            return None
        try:
            if self._write_overlay is None:
                self._write_overlay = load_overlay()
        except NodeOverlayError as exc:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                f"no runner overlay is configured: {exc}",
            )
        organization, _ = split_repository(request.repo)
        lowered_organization = organization.lower()
        if request.operation is EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_ADD:
            moves = self._write_overlay.runner_group_moves
            if moves is not None and any(
                entry.organization.lower() == lowered_organization
                and entry.group_id == request.runner_group_id
                and entry.name == request.runner_name
                for entry in moves.entries
            ):
                return None
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                f"moving runner {request.runner_name} into runner group "
                f"{request.runner_group_id} on organization {organization} is not "
                "in the node's runner_group_moves overlay; no call made",
            )
        if request.operation in (
            EnumRepoWriteOperation.RUNNER_GROUP_GET,
            EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_LIST,
        ):
            group_reads = self._write_overlay.runner_group_reads
            if group_reads is None:
                return self._preflight_refusal(
                    request,
                    EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                    "the node's overlay declares no runner_group_reads; no call made",
                )
            group_id = request.runner_group_id
            if group_id is None:  # defensive; the request validator enforces this
                return self._preflight_refusal(
                    request,
                    EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                    f"{request.operation.value} requires runner_group_id; no call made",
                )
            if any(
                entry.organization.lower() == lowered_organization
                and entry.group_id == group_id
                for entry in group_reads.entries
            ):
                return None
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                f"runner group {group_id} on organization {organization} is not in "
                "the node's runner_group_reads overlay; no call made",
            )
        overlay = self._write_overlay.runner_removals
        if overlay is None:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                "the node's overlay declares no runner_removals; no call made",
            )
        if request.operation is EnumRepoWriteOperation.RUNNER_LIST:
            if any(
                entry.organization.lower() == lowered_organization
                for entry in overlay.entries
            ):
                return None
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                f"no runner_removals entry names organization {organization}; "
                "no call made",
            )
        name = request.runner_name
        if name is None:  # defensive; the request validator enforces this
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
                "runner_remove requires runner_name; no call made",
            )
        if any(
            entry.organization.lower() == lowered_organization and entry.name == name
            for entry in overlay.entries
        ):
            return None
        return self._preflight_refusal(
            request,
            EnumRepoWriteRefusal.RUNNER_NOT_ALLOWED,
            f"runner {name} on organization {organization} is not in the "
            "node's runner_removals overlay; no call made",
        )

    def _required_context_refusal(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | None:
        """Refuse a required_context_apply the overlay does not allow, before any call.

        The overlay's ``required_contexts`` names each (repository, branch, context) the
        node may add to a branch's protection; any other triple, and a missing overlay,
        is refused, never defaulted from a value here.
        """
        if request.operation is not EnumRepoWriteOperation.REQUIRED_CONTEXT_APPLY:
            return None
        try:
            if self._write_overlay is None:
                self._write_overlay = load_overlay()
        except NodeOverlayError as exc:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.REQUIRED_CONTEXT_NOT_ALLOWED,
                f"no required_contexts overlay is configured: {exc}",
            )
        allowed = self._write_overlay.required_contexts
        if allowed is not None and any(
            entry.repository.lower() == request.repo.lower()
            and entry.branch == request.protected_branch
            and entry.context == request.required_context
            for entry in allowed.entries
        ):
            return None
        return self._preflight_refusal(
            request,
            EnumRepoWriteRefusal.REQUIRED_CONTEXT_NOT_ALLOWED,
            f"{request.required_context} on {request.repo} {request.protected_branch} "
            "is not in the node's required_contexts overlay; no call made",
        )

    def _label_refusal(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | None:
        """Refuse a pr_label naming a label the overlay does not allow, before any call.

        The overlay is read the first time a pr_label needs it, so no other
        operation depends on it; one that cannot be read refuses the label
        write, never falls back to a value here.
        """
        if request.operation is not EnumRepoWriteOperation.PR_LABEL:
            return None
        try:
            if self._write_overlay is None:
                self._write_overlay = load_overlay()
        except NodeOverlayError as exc:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.LABEL_NOT_ALLOWED,
                f"no allowed-label overlay is configured for pr_label: {exc}",
            )
        allowed = set(self._write_overlay.pr_label.allowed_labels)
        refused = sorted(
            {*(request.add_labels or ()), *(request.remove_labels or ())} - allowed
        )
        if not refused:
            return None
        return self._preflight_refusal(
            request,
            EnumRepoWriteRefusal.LABEL_NOT_ALLOWED,
            f"label(s) {', '.join(refused)} are not in the node's allowed pr_label "
            "set; no call made",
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

    async def handle(self, request: ModelRepoWriteRequest) -> Result:
        """Run one write; dry_run plans its requests and sends nothing."""
        key = (request.repo.lower(), request.operation.value, request.idempotency_key)
        digests = _request_digests(request)
        record = self._done.get(key)
        if record is not None:
            done_digests, done = record
            differing = sorted(
                name
                for name in done_digests.keys() | digests.keys()
                if done_digests.get(name) != digests.get(name)
            )
            if differing:
                return self._preflight_refusal(
                    request,
                    EnumRepoWriteRefusal.IDEMPOTENCY_KEY_CONFLICT,
                    f"idempotency key {request.idempotency_key} was already used "
                    f"for a {request.operation.value} on {request.repo} that "
                    f"differs in {', '.join(differing)}; the recorded write's "
                    "result is not replayed and no call is made",
                )
            if not await self._org_secret_rotated(request, key):
                return done.model_copy(
                    update={"correlation_id": request.correlation_id, "replayed": True}
                )
        refused = await self._lease_refusal(request)
        if refused is not None:
            return refused
        refused = self._claim_refusal(request)
        if refused is not None:
            return refused
        refused = self._ready_refusal(request)
        if refused is not None:
            return refused
        refused = self._label_refusal(request)
        if refused is not None:
            return refused
        refused = self._required_context_refusal(request)
        if refused is not None:
            return refused
        variable_plan = self._variable_plan(request)
        if isinstance(variable_plan, ModelRepoWriteFailed):
            return variable_plan
        secret_plan = self._org_secret_plan(request)
        if isinstance(secret_plan, ModelRepoWriteFailed):
            return secret_plan
        runner_refusal = self._runner_preflight(request)
        if runner_refusal is not None:
            return runner_refusal
        mode = (
            EnumRepoWriteMode.DRY_RUN
            if request.dry_run
            else self._config.mode_for(request.repo)
        )
        if mode is EnumRepoWriteMode.DRY_RUN:
            return ModelRepoWriteCompleted(
                correlation_id=request.correlation_id,
                operation=request.operation,
                repo=request.repo,
                mode=mode,
                idempotency_key=request.idempotency_key,
                requested_by_lane=request.requested_by_lane,
                pr_number=request.pr_number,
                requests=planned_requests(
                    request, secret_plan, draft=self.opens_draft(request)
                ),
                secret_name=request.secret_name
                if request.operation is EnumRepoWriteOperation.REPO_SECRET_SET
                else None,
                secret_store_entry=secret_plan.entry.secret_ref
                if request.operation is EnumRepoWriteOperation.REPO_SECRET_SET
                and secret_plan is not None
                else None,
            )
        identity: str | None = None
        if self._transport is not None:
            transport: ProtocolGithubRepoWriteTransport = self._transport
        else:
            try:
                credential = await self._credential(
                    request.repo, request.credential_operation
                )
            except (GitHubAppCredentialMissingError, GitHubAppIdentityError) as exc:
                return self._preflight_refusal(
                    request, EnumRepoWriteRefusal.CREDENTIAL_UNAVAILABLE, str(exc)
                )
            transport = UrllibGithubLandingTransport(credential.token)
            identity = (
                credential.reason
                if credential.identity is EnumGithubIdentity.APP
                else self.identity
            )
            _log.info(
                "repo-write identity %s %s -> %s (%s)",
                request.operation.value,
                request.repo,
                credential.identity.value,
                credential.reason,
            )
        run = _Run(self, request, transport, identity=identity)
        run.variable_plan = variable_plan
        run.org_secret_plan = secret_plan
        try:
            result: Result = await self._run(run)
        except _RefusedError as exc:
            result = exc.failed
        # A repository variable, and a runner, is read back from GitHub on
        # every call, so a repeat finds the answer already there without a
        # record: a record would hide a value or a registration that changed
        # since the first call.
        if isinstance(result, ModelRepoWriteCompleted) and request.operation not in (
            EnumRepoWriteOperation.REPO_VARIABLE_SET,
            EnumRepoWriteOperation.REPO_VARIABLE_GET,
            EnumRepoWriteOperation.RUNNER_LIST,
            EnumRepoWriteOperation.RUNNER_REMOVE,
            EnumRepoWriteOperation.RUNNER_GROUP_GET,
            EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_ADD,
            EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_LIST,
        ):
            self._done[key] = (digests, result)
            if run.org_secret_digest is not None:
                self._org_secret_digests[key] = run.org_secret_digest
            else:
                self._org_secret_digests.pop(key, None)
            while len(self._done) > _IDEMPOTENCY_RECORD_SIZE:
                evicted, _ = self._done.popitem(last=False)
                self._org_secret_digests.pop(evicted, None)
        _log.info(
            "repo-write %s %s lane=%s -> %s",
            request.operation.value,
            request.repo,
            request.requested_by_lane,
            getattr(result, "reason", result.outcome),
        )
        return result

    async def _lease_refusal(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | None:
        lease = request.lease
        if lease is None:
            return None
        left = lease.expires_at.timestamp() - self._clock()
        if left < self._deadline:
            expires_at = lease.expires_at.astimezone(UTC)
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.LEASE_EXPIRED,
                f"lease {lease.kind} {lease.resource} fence {lease.fence} expires "
                f"at {expires_at:%Y-%m-%dT%H:%M:%SZ} (UTC), {left:.0f}s away, "
                f"inside the effect's {self._deadline:.0f}s deadline; no call made",
            )
        if self._fence is None:
            return self._preflight_refusal(
                request,
                EnumRepoWriteRefusal.LEASE_UNREADABLE,
                "no fence port is wired in this runtime; a leased write is "
                "refused, no call made",
            )
        try:
            answer = await self._fence.check_fence(
                kind=lease.kind, resource=lease.resource, fence=lease.fence
            )
        except Exception:
            _log.warning("repo-write fence port check failed; leased write refused")
            status = EnumRepoWriteFenceStatus.UNKNOWN
        else:
            try:
                status = EnumRepoWriteFenceStatus(str(answer))
            except ValueError:
                status = EnumRepoWriteFenceStatus.UNKNOWN
        if status is EnumRepoWriteFenceStatus.OK:
            return None
        if status is EnumRepoWriteFenceStatus.STALE:
            reason = EnumRepoWriteRefusal.LEASE_FENCE_STALE
            detail = (
                f"fence {lease.fence} on {lease.kind} {lease.resource} is stale: "
                "a newer grant holds the resource; no call made"
            )
        elif status is EnumRepoWriteFenceStatus.EXPIRED:
            reason = EnumRepoWriteRefusal.LEASE_EXPIRED
            detail = (
                f"no live grant holds {lease.kind} {lease.resource} "
                f"fence {lease.fence}; no call made"
            )
        else:
            reason = EnumRepoWriteRefusal.LEASE_UNREADABLE
            detail = (
                f"the fence port could not read {lease.kind} {lease.resource} "
                f"fence {lease.fence}; no call made"
            )
        return self._preflight_refusal(request, reason, detail)

    def _claim_refusal(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | None:
        if request.operation is not EnumRepoWriteOperation.PR_CLOSE:
            return None
        now = datetime.fromtimestamp(self._clock(), tz=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        detail = self._claim_detail(request, now)
        if detail is None:
            return None
        return self._preflight_refusal(
            request, EnumRepoWriteRefusal.CLAIM_NOT_HELD, detail
        )

    def _ready_refusal(
        self, request: ModelRepoWriteRequest
    ) -> ModelRepoWriteFailed | None:
        """Refuse a mark-ready asked by a lane without the declared right (OMN-28340)."""
        marks_ready = request.operation is EnumRepoWriteOperation.PR_READY or (
            request.operation is EnumRepoWriteOperation.PR_EDIT
            and request.draft is False
        )
        lane = request.requested_by_lane
        if not marks_ready or any(
            fnmatchcase(lane, pattern) for pattern in _READY_RIGHT.lanes
        ):
            return None
        return self._preflight_refusal(
            request,
            EnumRepoWriteRefusal.READY_NOT_ALLOWED,
            f"{request.requested_by_lane} holds no ready right: a lane with the right "
            "marks the pull request ready after a second reader; no call made",
        )

    def opens_draft(self, request: ModelRepoWriteRequest) -> bool:
        """The draft state a pr_create sends: only an automation keeps what it asked."""
        if request.requested_by_lane in _READY_RIGHT.automations:
            return bool(request.draft)
        return True

    def _preflight_refusal(
        self,
        request: ModelRepoWriteRequest,
        reason: EnumRepoWriteRefusal,
        detail: str,
    ) -> ModelRepoWriteFailed:
        return ModelRepoWriteFailed(
            correlation_id=request.correlation_id,
            operation=request.operation,
            repo=request.repo,
            mode=EnumRepoWriteMode.DRY_RUN
            if request.dry_run
            else self._config.mode_for(request.repo),
            idempotency_key=request.idempotency_key,
            requested_by_lane=request.requested_by_lane,
            pr_number=request.pr_number,
            reason=reason,
            detail=detail,
        )

    def _claim_detail(self, request: ModelRepoWriteRequest, now: str) -> str | None:
        """Why the requester does not hold the PR; None when it does.

        A live claim in the registry the effect reads decides: it is the
        requester's or a peer's. With none there, the claim the caller carried
        is checked; with neither, the close is refused.
        """
        claims_dir = request.claims_dir or self._runtime_claims_dir
        held = (
            self._claims.active_claim(
                claims_dir=claims_dir, pr_key=request.pr_key, now=now
            )
            if claims_dir
            else None
        )
        if held is not None:
            return registry_claim_refusal(held, request)
        if request.claim is None:
            return f"no live claim on {request.pr_key}; pr_close needs one"
        return carried_claim_refusal(request.claim, request, now)

    async def _credential(self, repo: str, operation: str) -> GithubCredential:
        """The credential one write is sent with (OMN-27927).

        The writer App's installation token for ``repo``, unless the contract's
        ``github_identity.personal_operations`` names ``operation`` or the App's
        refs are absent; see :mod:`omnimarket.handlers.github_app_installation_token`.
        """
        credential = await github_credential_async(_CONTRACT_PATH, operation, repo=repo)
        secret = credential.token
        if credential.identity is EnumGithubIdentity.APP:
            return credential
        # A resolved but refused token never changes identities by taking the App path.
        assert_github_token_is_actor(
            ModelLaneWriteIdentity.from_env(os.environ),
            token=secret.get_secret_value(),
        )
        return credential

    async def _run(self, run: _Run) -> ModelRepoWriteCompleted:
        op = run.command.operation
        if op is EnumRepoWriteOperation.PR_CREATE:
            return await _pr_create(run)
        if op is EnumRepoWriteOperation.PR_EDIT:
            return await _pr_edit(run)
        if op is EnumRepoWriteOperation.PR_READY:
            return await _pr_ready(run)
        if op is EnumRepoWriteOperation.PR_CLOSE:
            return await _pr_close(run)
        if op is EnumRepoWriteOperation.PR_COMMENT:
            return await _pr_comment(run)
        if op is EnumRepoWriteOperation.PR_THREAD_REPLY:
            return await _pr_thread_reply(run)
        if op is EnumRepoWriteOperation.PR_THREAD_RESOLVE:
            return await _pr_thread_resolve(run)
        if op is EnumRepoWriteOperation.PR_LABEL:
            return await _pr_label(run)
        if op is EnumRepoWriteOperation.REPO_VARIABLE_SET:
            return await _repo_variable_set(run)
        if op is EnumRepoWriteOperation.REPO_VARIABLE_GET:
            return await _repo_variable_get(run)
        if op is EnumRepoWriteOperation.RUNNER_LIST:
            return await _runner_list(run)
        if op is EnumRepoWriteOperation.RUNNER_REMOVE:
            return await _runner_remove(run)
        if op is EnumRepoWriteOperation.RUNNER_GROUP_GET:
            return await _runner_group_get(run)
        if op is EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_ADD:
            return await _runner_group_member_add(run)
        if op is EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_LIST:
            return await _runner_group_member_list(run)
        if op in (
            EnumRepoWriteOperation.ORG_SECRET_SET,
            EnumRepoWriteOperation.REPO_SECRET_SET,
        ):
            return await _org_secret_set(run, self._org_secret_reader)
        if op is EnumRepoWriteOperation.PR_REVIEW_POST:
            return await _pr_review_post(run)
        if op is EnumRepoWriteOperation.CHECK_RUN_CREATE:
            return await _check_run_create(run)
        if op is EnumRepoWriteOperation.COMMIT_STATUS_CREATE:
            return await _commit_status_create(run)
        if op is EnumRepoWriteOperation.REQUIRED_CONTEXT_APPLY:
            return await _required_context_apply(run)
        return await _workflow_dispatch(run)


# --- what a pull request may publish (OMN-28116) --------------------------------


async def _ticket_tracker() -> AdapterLinearGraphQLProjectTracker:
    """The tracker keyed by the secret this node's contract declares."""
    ref = contract_secret_ref(_CONTRACT_PATH, "LINEAR_API_KEY")
    secret = await resolve_api_key_async(ref, env_var_fallback=ref)
    if secret is None:
        raise RuntimeError(f"api_key_ref {ref!r} resolved to None")
    return AdapterLinearGraphQLProjectTracker(api_key=secret.get_secret_value())


# Every closing word, then the ticket ids it reaches through markup, links and lists.
# The word is followed by space or markup, so a title form such as fix(OMN-n) is not one.
_CLOSING_WORD = (
    r"(?<![A-Za-z0-9-])(?:close[sd]?|closing|fix(?:es|ed|ing)?|resolve[sd]?|resolving"
    r"|complete[sd]?|completing|implement(?:s|ed|ing)?)(?=[\s:*_~\[])"
)
# A link whose text holds no id comes first: the repeat below never backtracks.
_CLOSING_GAP = (
    r"(?:\[(?![^\]\n]*OMN-)[^\]\n]*[A-Za-z0-9][^\]\n]*\]\("
    r"|https?://[^\s()<>\]]*?/issue/"
    r"|\b(?:and|tickets?|issues?)\b"
    r"|[\s,;:&+/*_~`()<>#.='\"|\-\u2013\u2014\[\]])"
)
_CLOSING = re.compile(
    _CLOSING_WORD + r"(?:" + _CLOSING_GAP + r"*+OMN-[0-9]+(?:/[\w-]*)?)+",
    re.IGNORECASE,
)
_TICKET_ID = re.compile(r"OMN-[0-9]+", re.IGNORECASE)
# Any letter and three digits of the lab's naming shape: used only when the table is unread.
_HOST_SHAPE = re.compile(r"(?<![A-Za-z0-9])h[0-9]{3}(?![A-Za-z0-9])", re.IGNORECASE)
_CRITERION_BOX = re.compile(
    r"^[ \t>]*(?:(?:[-*+]|[0-9]+[.)])[ \t]+)?\\?\[([^\]\n]?)\\?\](?!\()", re.MULTILINE
)


def closing_tickets(body: str) -> tuple[str, ...]:
    """The tickets ``body`` closes, each once. Quoted and fenced text counts too."""
    return tuple(
        dict.fromkeys(
            ticket.upper()
            for match in _CLOSING.finditer(body)
            for ticket in _TICKET_ID.findall(match.group(0))
        )
    )


def lab_hosts_named(names: tuple[str, ...], *texts: str) -> tuple[str, ...]:
    """The host names of ``names`` that ``texts`` carry, in any letter case."""
    if not names:
        return ()
    pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:"
        + "|".join(re.escape(name) for name in names)
        + r")(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    return tuple(
        dict.fromkeys(
            found.lower() for text in texts for found in pattern.findall(text)
        )
    )


def _refused_host_names() -> tuple[str, ...] | None:
    """Every name of every row of the lab host table and of the fixed lab host list;
    None when the table cannot be read."""
    try:
        table = resolve_lab_hosts_table()
    except NodeOverlayError:
        return None
    declared = (name for host in table.hosts for name in (host.name, *host.hostnames))
    return tuple(dict.fromkeys((*declared, *LAB_HOSTS)))


async def _left_open(ticket: str) -> str | None:
    """Why ``ticket`` must not be closed: a box not ticked, or criteria that cannot be
    read. A box counts whatever its label. None when every box is ticked."""
    try:
        tracker = await _ticket_tracker()
    except Exception as error:
        return f"no ticket tracker could be built ({type(error).__name__})"
    try:
        try:
            issue = await tracker.get_issue(ticket)
        except Exception as error:
            return f"its criteria could not be read ({type(error).__name__})"
        if issue.identifier != ticket:
            return "its criteria could not be read"
        marks = _CRITERION_BOX.findall(issue.description or "")
        if not marks:
            return "it has no criterion box to read"
        open_count = sum(1 for mark in marks if mark not in ("x", "X"))
        if open_count:
            return f"{open_count} of its criterion boxes are not ticked"
        return None
    finally:
        with contextlib.suppress(Exception):  # a failed close changes no verdict
            await tracker.close()


async def _refuse_published_text(run: _Run, title: str, body: str) -> None:
    """Refuse a title or body about to be written that names a lab host in a public
    repository, or closes a ticket that has a criterion not ticked."""
    repo = run.command.repo
    names = _refused_host_names()
    if names is None:
        hosts = tuple(dict.fromkeys(_HOST_SHAPE.findall(f"{title}\n{body}")))
    else:
        hosts = lab_hosts_named(names, title, body)
    if hosts:
        found = await run.send(
            ModelGithubHttpRequest(method="GET", path=f"/repos/{repo}")
        )
        if (found.body or {}).get("private") is not True:
            detail = (
                f"{repo} is public and its pull request names a lab host "
                f"({', '.join(hosts)}); write the role instead, as in host=lab. "
                "Nothing published"
            )
            if names is None:
                detail += " (the lab host table could not be read, so any host-shaped name is refused)"
            raise run.refused(EnumRepoWriteRefusal.PUBLIC_HOST_NAME, detail)
    for ticket in closing_tickets(title + "\n" + body):
        why = await _left_open(ticket)
        if why:
            raise run.refused(
                EnumRepoWriteRefusal.CLOSES_WITH_OPEN_CRITERION,
                f"the change closes {ticket} and {why}; write `Refs {ticket}` instead. Nothing published",
            )


# --- operations ----------------------------------------------------------------


async def _pr_create(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    head, base, title = c.head or "", c.base or "", c.title or ""
    await run.expect_branch_tip(head)
    existing = (await run.send(open_pulls_for_head_request(c.repo, head))).body or {}
    prs = existing.get("value")
    if isinstance(prs, list) and prs and isinstance(prs[0], dict):
        pr = prs[0]
        return run.completed(
            pr_number=_int_at(pr, "number"),
            replayed=True,
            html_url=_str_at(pr, "html_url"),
            head_sha=_str_at(pr, "head", "sha"),
        )
    notes: tuple[str, ...] = ()
    if await _repo_runs_hosted_gate(run, base):
        notes = await _pr_create_contract_precondition(run)
    body = c.body or ""
    head_ref = c.expected_head_sha or head
    body, parity_notes = await _lab_parity_body(
        run,
        body,
        lambda: _compared_files(run, base, head_ref),
        base=base,
        head=head_ref,
    )
    notes += parity_notes
    await _refuse_published_text(run, title, body)
    draft = run.opens_draft(c)
    if draft and c.draft is False:
        notes += (
            f"opened as a draft: {c.requested_by_lane} opens no ready pull request; "
            "a lane with the ready right marks it ready",
        )
    created = (
        await run.send(
            create_pull_request_request(
                c.repo,
                title=title,
                head=head,
                base=base,
                body=body,
                draft=draft,
            )
        )
    ).body
    return run.completed(
        pr_number=_int_at(created, "number"),
        html_url=_str_at(created, "html_url"),
        head_sha=_str_at(created, "head", "sha"),
        notes=notes,
    )


async def _repo_runs_hosted_gate(run: _Run, base: str) -> bool:
    """Whether the contract precondition applies to this repository.

    The known gated repositories apply it with no read. Any other applies it when
    its base branch carries the caller workflow of the hosted evidence gate: a 404
    reads not gated, and a read that cannot be made refuses with its reason.
    """
    c = run.command
    if c.repo.rsplit("/", 1)[-1].lower() in M4_REPOSITORIES:
        return True
    response = await run.send(
        ModelGithubHttpRequest(
            method="GET",
            path=f"/repos/{c.repo}/contents/{CALLER_WORKFLOW_PATH}?ref={quote(base, safe='')}",
        ),
        allow_not_found=True,
    )
    return response.status != 404


async def _pr_create_contract_precondition(run: _Run) -> tuple[str, ...]:
    """Read each cited contract at one immutable head before sending POST."""
    c = run.command
    tickets = cited_tickets(c.title or "")
    if not tickets:
        raise run.refused(
            EnumRepoWriteRefusal.CONTRACT_REQUIRED,
            "pull request title must cite at least one OMN-[0-9]+ ticket",
        )
    head = c.head or ""
    ref = (await run.send(git_ref_request(c.repo, head))).body or {}
    sha = _str_at(ref, "object", "sha")
    if (
        sha is None
        or re.fullmatch(r"[0-9a-fA-F]{40}", sha) is None
        or (c.expected_head_sha and sha != c.expected_head_sha)
    ):
        raise run.refused(
            EnumRepoWriteRefusal.HEAD_MOVED, "PR head is unreadable or moved"
        )
    base = c.base or ""
    gated = c.repo.rsplit("/", 1)[-1].lower() not in M4_REPOSITORIES
    parents: tuple[str, ...] | None = ()
    notes: tuple[str, ...] = ()
    if gated:
        parents, note = load_parent_tickets()
        if note is not None:
            notes = (note,)
    comparison: dict[str, object] = {}
    merge_base: str | None = None
    unread = ""
    exempt: bool | None = None
    for ticket in tickets:
        text = await _read_contract(run, ticket, sha)
        base_text = None
        if text is not None:
            # One comparison pins both the evidence baseline and the diff for
            # every ticket. A newer commit on the target branch owns no part
            # of this pull request.
            if merge_base is None and not unread:
                try:
                    comparison = (
                        await run.send(compare_request(c.repo, base, sha))
                    ).body or {}
                    candidate = _str_at(comparison, "merge_base_commit", "sha")
                    if candidate and re.fullmatch(r"[0-9a-fA-F]{40}", candidate):
                        merge_base = candidate
                    else:
                        unread = "the comparison names no valid merge base"
                except _RefusedError as exc:
                    unread = exc.failed.detail
            try:
                # Only the pre-existing static checks use the target as a
                # fallback on a failed comparison. It cannot grant an exemption.
                base_text = await _read_contract(run, ticket, merge_base or base)
            except _RefusedError as exc:
                if gated:
                    raise
                notes += (
                    f"{ticket}: carried evidence not judged: the base contract was "
                    f"not read ({exc.failed.detail})",
                )
        judge = partial(
            contract_prerequisite,
            ticket,
            text,
            base_text=base_text,
            parent_tickets=parents if gated else None,
            cited=tickets,
        )
        failure = judge(refuse_carried=False)
        if failure:
            raise run.refused(EnumRepoWriteRefusal.CONTRACT_REQUIRED, failure)
        carried = judge(refuse_carried=True)
        if carried is None and merge_base is not None:
            continue
        if not unread and exempt is None and merge_base is not None:
            try:
                exempt = await _diff_exempts_evidence(run, comparison, merge_base, sha)
            except _RefusedError as exc:
                unread = exc.failed.detail
            except ValueError as exc:
                unread = str(exc)
        if exempt:
            continue
        if unread:
            unread_note = f"the change's diff was not read ({unread})"
            if not gated:
                notes += (f"{ticket}: carried evidence not judged: {unread_note}",)
                continue
            carried = f"{carried or ticket}; {unread_note}"
        if carried:
            raise run.refused(EnumRepoWriteRefusal.CONTRACT_REQUIRED, carried)
    # A branch can move while the content reads run. Refuse before creation.
    latest = (await run.send(git_ref_request(c.repo, head))).body or {}
    if _str_at(latest, "object", "sha") != sha:
        raise run.refused(
            EnumRepoWriteRefusal.HEAD_MOVED, "PR head moved during contract preflight"
        )
    return notes


# Only the pin forms in the caller evidence workflow can use its line-swap
# exemption. Capture every byte around the value, including the line ending.
_DEPENDENCY_FILES = frozenset(DEPENDENCY_LOCK_BASENAMES + DEPENDENCY_MANIFEST_BASENAMES)
_PIN_FILES = {".github/sibling-pins.yaml", ".github/omnimarket-contract-pin.yaml"}
_HOOKS = ".pre-commit-config.yaml"
_RUNNER_LOCK = "docker/runners/runner-image.lock.json"
_SHA = r"[0-9a-f]{40}"
_KEY = r" *(?:- +)?[A-Za-z0-9_.-]+: +"
_WORKFLOW_PIN = re.compile(
    rf"( *(?:- +)?(?:ref: +|uses: +[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@))({_SHA})"
)
_MAPPING_PIN = re.compile(rf"({_KEY})({_SHA}|v?\d+(?:\.\d+)+)")
_LOCK_DIGEST = re.compile(rf"({_KEY})([0-9a-f]{{64}})")
_HOOK_REV = re.compile(r"( *rev: +)(dev-[0-9]{14}-[0-9a-f]{12})")
_HOOK_OWNER = re.compile(
    r" *- +repo: +https://github\.com/OmniNode-ai/[A-Za-z0-9_.-]+ *"
)


type _EvidenceContents = dict[str, tuple[str | None, str | None]]


def _pin_swaps(
    path: str, contents: _EvidenceContents, *, lock: str | None, has_manifest: bool
) -> bool:
    """Every edit must replace a pin in place, with a pin of the same kind."""
    new, old = contents[path]
    if new is None or old is None:
        return False
    digests = None
    if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
        pattern = _WORKFLOW_PIN
    elif path in _PIN_FILES:
        pattern = _MAPPING_PIN
    elif path == _HOOKS:
        if not has_manifest:
            return False
        pattern = _HOOK_REV
    else:
        if lock is None or not path.endswith((".yml", ".yaml")):
            return False
        new_lock, old_lock = contents[lock]
        if old_lock is None or new_lock is None:
            return False
        digests = (
            hashlib.sha256(old_lock.encode()).hexdigest(),
            hashlib.sha256(new_lock.encode()).hexdigest(),
        )
        pattern = _LOCK_DIGEST

    base = old.splitlines(keepends=True)
    head = new.splitlines(keepends=True)
    swapped = False
    for tag, i, end_i, j, end_j in difflib.SequenceMatcher(
        None, base, head, autojunk=False
    ).get_opcodes():
        if tag == "equal":
            continue
        if tag != "replace" or end_i - i != end_j - j:
            return False
        for offset in range(end_i - i):
            before, after = base[i + offset], head[j + offset]
            left, right = pattern.match(before), pattern.match(after)
            if left is None or right is None or left[1] != right[1]:
                return False
            tail = before[left.end() :]
            if tail != after[right.end() :] or not re.fullmatch(
                r"(?: +#[^\r\n]*)?(?:\r\n?|\n)?", tail
            ):
                return False
            if left[2] == right[2] or bool(re.fullmatch(_SHA, left[2])) != bool(
                re.fullmatch(_SHA, right[2])
            ):
                return False
            if digests is not None and (left[2], right[2]) != digests:
                return False
            if path == _HOOKS:
                owner = next(
                    (
                        line.rstrip("\r\n")
                        for line in reversed(head[: j + offset])
                        if line.lstrip().startswith("- repo:")
                    ),
                    "",
                )
                if not _HOOK_OWNER.fullmatch(owner):
                    return False
            swapped = True
    return swapped


def _writer_diff(paths: list[str], contents: _EvidenceContents) -> bool:
    """Use the verifier's classifiers, including its changelog insertion rule."""
    if classify_writer_app_exemption(paths, contents=contents)[0]:
        return True
    manifests = [p for p in paths if Path(p).name in _DEPENDENCY_FILES]
    others = [p for p in paths if p not in manifests]
    projects = [p for p in manifests if Path(p).name == "pyproject.toml"]
    if not others:
        return False
    if manifests:
        new, old = contents[projects[0]] if projects else (None, None)
        if not classify_dependency_pin_only(
            manifests, pyproject_head=new, pyproject_base=old
        )[0]:
            return False
    locks = [p for p in manifests if Path(p).name == "uv.lock"]
    lock = locks[0] if len(locks) == 1 else None
    return all(
        _pin_swaps(path, contents, lock=lock, has_manifest=bool(manifests))
        for path in others
    )


def _runner_only(contents: _EvidenceContents, compose: str | None) -> bool:
    """Reconstruct the allowed digest edits byte for byte."""
    new, old = contents[_RUNNER_LOCK]
    if not old or not new or old == new:
        return False
    before, after = json.loads(old), json.loads(new)
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    expected = old
    for key in ("identity_digest", "shared_env_digest"):
        a, b = before.get(key), after.get(key)
        if not (
            isinstance(a, str)
            and isinstance(b, str)
            and len(a) == len(b)
            and re.fullmatch("[0-9a-f]+", b)
        ):
            return False
        expected = expected.replace(f'"{key}": "{a}"', f'"{key}": "{b}"', 1)
    if expected != new or compose is None:
        return expected == new

    new, old = contents[compose]
    if not old or not new:
        return False
    image = (
        Path(compose)
        .name.removeprefix("docker-compose.runners-")
        .removesuffix("-ephemeral.yml")
    )
    prefix = f"image: omninode-runner-{image}:v{after.get('image_version')}-"
    before_lines, after_lines = old.split("\n"), new.split("\n")
    if len(before_lines) != len(after_lines):
        return False
    edits = [(a, b) for a, b in zip(before_lines, after_lines, strict=True) if a != b]
    if len(edits) != 1:
        return False
    before_line, after_line = edits[0]
    match = re.fullmatch(rf"(\s*{re.escape(prefix)})[0-9a-f]+", before_line)
    return match is not None and after_line == match[1] + after["identity_digest"]


def _version_only(contents: _EvidenceContents, compose: str | None) -> bool:
    """The any-author rule compares parsed documents except for two versions."""
    new, old = contents["pyproject.toml"]
    if not old or not new:
        return False
    try:
        before, after = tomllib.loads(old), tomllib.loads(new)
        name = after["project"]["name"]
        if not name:
            return False
        moved = before["project"]["version"] != after["project"]["version"]
        before["project"]["version"] = after["project"]["version"]
        if before != after:
            return False
        new, old = contents.get("uv.lock", (None, None))
        if (old is None) != (new is None):
            return False
        if old is not None and new is not None:
            before, after = tomllib.loads(old), tomllib.loads(new)
            if before != after:
                normalized = str(name).lower().replace("_", "-")
                original, updated = [
                    [
                        pkg
                        for pkg in doc.get("package", [])
                        if str(pkg.get("name", "")).lower().replace("_", "-")
                        == normalized
                    ]
                    for doc in (before, after)
                ]
                if (
                    len(original) != 1
                    or len(updated) != 1
                    or "version" not in original[0]
                ):
                    return False
                original[0]["version"] = updated[0].get("version")
                if before != after:
                    return False
        if _RUNNER_LOCK in contents:
            return moved and _runner_only(contents, compose)
        return compose is None
    except (ValueError, KeyError, AttributeError, TypeError):
        return False


async def _tree_modes(run: _Run, ref: str, paths: set[str]) -> dict[str, str]:
    """A comparison's 'modified' status alone does not establish unchanged modes."""
    response = await run.send(
        ModelGithubHttpRequest(
            method="GET", path=f"/repos/{run.command.repo}/git/trees/{ref}?recursive=1"
        )
    )
    body = response.body or {}
    entries = body.get("tree")
    if body.get("truncated") or not isinstance(entries, list):
        return {}
    return {
        entry["path"]: entry["mode"]
        for entry in entries
        if isinstance(entry, dict)
        and entry.get("path") in paths
        and isinstance(entry.get("mode"), str)
    }


async def _empty_release(
    run: _Run,
    comparison: dict[str, object],
    merge_base: str,
    head: str,
) -> bool:
    """An empty release needs the release title, one common base and identical trees."""
    repo = run.command.repo.rsplit("/", 1)[-1]
    title = re.fullmatch(
        rf"chore: release {re.escape(repo)} ([0-9]+\.[0-9]+\.[0-9]+) \({re.escape(_RELEASE_TICKET)}\)",
        run.command.title or "",
    )
    if not title:
        return False
    tree = _str_at(comparison, "merge_base_commit", "commit", "tree", "sha")
    if head != merge_base:
        commit = (await run.send(git_commit_request(run.command.repo, head))).body or {}
        if not tree or _str_at(commit, "tree", "sha") != tree:
            return False
        # The comparison names just one best common ancestor. It is unique
        # when it is a tip or the empty release commit's only parent.
        if _str_at(comparison, "base_commit", "sha") != merge_base:
            parents = commit.get("parents")
            if not (
                isinstance(parents, list)
                and len(parents) == 1
                and isinstance(parents[0], dict)
                and parents[0].get("sha") == merge_base
            ):
                return False
    modes = await _tree_modes(run, head, {"pyproject.toml", "CHANGELOG.md"})
    if "CHANGELOG.md" in modes or modes.get("pyproject.toml") not in {
        "100644",
        "100755",
    }:
        return False
    project = await _file_text(run, "pyproject.toml", head)
    try:
        version = tomllib.loads(project or "")["project"]["version"]
        return isinstance(version, str) and version == title[1]
    except (KeyError, TypeError, ValueError):
        return False


async def _diff_exempts_evidence(
    run: _Run,
    comparison: dict[str, object],
    merge_base: str,
    head: str,
) -> bool:
    """Classify the complete change at the same revisions used for ownership."""
    entries = comparison.get("files")
    if (
        not isinstance(entries, list)
        or len(entries) >= run.lab_parity_limits().compare_files
    ):
        raise ValueError("the changed-file list is missing or cut short")
    paths = set(_filenames(run, entries))
    paths.update(
        str(e["previous_filename"]) for e in entries if e.get("previous_filename")
    )
    writer = run.identity in OCC_WRITER_AUTHORS
    if not paths:
        return writer and await _empty_release(run, comparison, merge_base, head)

    # Reject unrelated paths before requesting blobs. In particular, a file
    # next to a release artifact cannot be dropped from the classifier input.
    manifests = {p for p in paths if Path(p).name in _DEPENDENCY_FILES}
    projects = {p for p in manifests if Path(p).name == "pyproject.toml"}
    if len(projects) > 1:
        return False
    compose = next(
        (
            p
            for p in paths
            if hashlib.sha256(p.encode()).hexdigest() == _COMPOSE_PATH_SHA256
        ),
        None,
    )
    version_paths = {"pyproject.toml", "uv.lock", _RUNNER_LOCK}
    if compose:
        version_paths.add(compose)
    version_candidate = paths <= version_paths and all(
        e.get("status") == "modified" and not e.get("previous_filename")
        for e in entries
    )
    release = "CHANGELOG.md" in paths and paths <= {
        "CHANGELOG.md",
        "pyproject.toml",
        "uv.lock",
    }
    plugins = all(
        Path(p).parent.name == PLUGIN_MANIFEST_DIR
        and Path(p).name in PLUGIN_MANIFEST_BASENAMES
        for p in paths
    )
    others = paths - manifests
    digest_paths = {
        p
        for p in others
        if p not in _PIN_FILES
        and p != _HOOKS
        and not p.startswith(".github/workflows/")
    }
    locks = manifests - projects
    pins = (
        all(p.endswith((".yml", ".yaml")) for p in others)
        and (not digest_paths or len(locks) == 1)
        and (_HOOKS not in others or bool(manifests))
    )
    contents: _EvidenceContents = {}
    if writer and (release or plugins or pins):
        # Lock-only changes need no blob unless a YAML digest depends on it.
        wanted = projects | others
        if release:
            wanted.add("pyproject.toml")
        elif pins and digest_paths:
            wanted |= locks
        for path in sorted(wanted):
            contents[path] = (
                await _file_text(run, path, head),
                await _file_text(run, path, merge_base),
            )
        for project in projects:
            if None in contents[project] and any(
                e["filename"] == project and e.get("status") == "modified"
                for e in entries
            ):
                raise ValueError(f"{project} is unreadable at one or both refs")
        return _writer_diff(sorted(paths), contents)
    if not version_candidate:
        return False

    runner_paths = paths - {"pyproject.toml", "uv.lock"}
    if runner_paths:
        if _RUNNER_LOCK not in paths or "pyproject.toml" not in paths:
            return False
        old_modes = await _tree_modes(run, merge_base, runner_paths)
        if old_modes.keys() != runner_paths or old_modes != await _tree_modes(
            run, head, runner_paths
        ):
            return False
    for path in sorted((paths | {"pyproject.toml", "uv.lock"}) - contents.keys()):
        contents[path] = (
            await _file_text(run, path, head),
            await _file_text(run, path, merge_base),
        )
    if any(None in contents[p] for p in paths):
        return False
    return _version_only(contents, compose)


async def _file_text(run: _Run, path: str, ref: str) -> str | None:
    """``path`` at ``ref`` as text, or ``None`` when that ref carries none."""
    response = await _read_manifest(run, quote(path), ref)
    if response is None:
        return None
    # Large files can be returned as metadata only. Resolve the immutable
    # blob on the same transport before comparing a lock or its digest.
    if _str_at(response.body, "encoding") == "none":
        oid = _str_at(response.body, "sha")
        if oid and re.fullmatch(r"[0-9a-fA-F]{40}", oid):
            response = await run.send(
                ModelGithubHttpRequest(
                    method="GET", path=f"/repos/{run.command.repo}/git/blobs/{oid}"
                )
            )
    content = _str_at(response.body, "content")
    if content is None or _str_at(response.body, "encoding") != "base64":
        raise ValueError(f"{path} at {ref}: the content is unreadable")
    return base64.b64decode("".join(content.split()), validate=True).decode("utf-8")


async def _read_contract(run: _Run, ticket: str, ref: str) -> str | None:
    """``contracts/<ticket>.yaml`` at ``ref``, or ``None`` when the path is absent."""
    response = await run.send(
        ModelGithubHttpRequest(
            method="GET",
            path=f"/repos/{run.command.repo}/contents/contracts/{ticket}.yaml?ref={quote(ref, safe='')}",
        ),
        allow_not_found=True,
    )
    if response.status == 404:
        return None
    body = response.body or {}
    content = _str_at(body, "content")
    if (
        body.get("type") != "file"
        or body.get("encoding") != "base64"
        or content is None
    ):
        raise run.refused(
            EnumRepoWriteRefusal.CONTRACT_REQUIRED,
            f"contracts/{ticket}.yaml: contract content is unreadable",
        )
    try:
        return base64.b64decode("".join(content.split()), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise run.refused(
            EnumRepoWriteRefusal.CONTRACT_REQUIRED,
            f"contracts/{ticket}.yaml: contract content is unreadable",
        ) from None


async def _pr_edit(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    number = c.pr_number or 0
    pr = await run.expect_pr_head()
    fields: dict[str, object] = {}
    if c.title is not None and c.title != pr.get("title"):
        fields["title"] = c.title
    if c.body is not None and c.body != (pr.get("body") or ""):
        fields["body"] = c.body
    if c.base is not None and c.base != _str_at(pr, "base", "ref"):
        fields["base"] = c.base
    current = str(pr.get("body") or "")
    head_sha = _str_at(pr, "head", "sha") or ""
    base = c.base or _str_at(pr, "base", "ref") or ""
    # A retarget changes the file list, so it is read against the new base.
    retargeted = "base" in fields
    body, notes = await _lab_parity_body(
        run,
        current if c.body is None else c.body,
        lambda: (
            _compared_files(run, base, head_sha)
            if retargeted
            else _pr_files(run, number)
        ),
        base=base,
        head=head_sha,
    )
    # The published body decides: a replayed edit that omits the supplied
    # statements must not write them away.
    if body != current:
        fields["body"] = body
    else:
        fields.pop("body", None)
    changed = bool(fields)
    if "title" in fields or "body" in fields:
        await _refuse_published_text(
            run,
            str(fields.get("title", "")),
            str(fields.get("body", "")),
        )
    if fields:
        await run.send(edit_pull_request_request(c.repo, number, fields))
    node_id = _str_at(pr, "node_id") or ""
    is_draft = bool(pr.get("draft", False))
    if c.draft is True and not is_draft:
        await run.send(convert_to_draft_request(node_id))
        changed = True
    elif c.draft is False and is_draft:
        await run.send(mark_ready_request(node_id))
        changed = True
    return run.completed(
        replayed=not changed,
        html_url=_str_at(pr, "html_url"),
        head_sha=_str_at(pr, "head", "sha"),
        notes=notes,
    )


# --- lab parity (OMN-18257) ----------------------------------------------------


def _filenames(run: _Run, entries: object) -> list[str]:
    if not isinstance(entries, list) or not all(
        isinstance(e, dict) and isinstance(e.get("filename"), str) for e in entries
    ):
        raise run.refused(
            EnumRepoWriteRefusal.LAB_PARITY_UNREADABLE,
            "the changed-file list is unreadable; nothing published",
        )
    return [str(e["filename"]) for e in entries]


async def _compared_files(run: _Run, base: str, head: str) -> list[str] | None:
    """The files ``head`` changes against ``base``; None when the list is cut."""
    response = await run.send(compare_request(run.command.repo, base, head))
    files = _filenames(run, (response.body or {}).get("files"))
    return None if len(files) >= run.lab_parity_limits().compare_files else files


async def _pr_files(run: _Run, number: int) -> list[str] | None:
    """Every page of a PR's changed files; None when the list is cut."""
    request: ModelGithubHttpRequest | None = pr_files_request(run.command.repo, number)
    files: list[str] = []
    for _ in range(run.lab_parity_limits().pull_file_pages):
        if request is None:
            break
        response = await run.send(request)
        files += _filenames(run, (response.body or {}).get("value"))
        request = next_page_request(response)
    cut = request is not None or len(files) >= run.lab_parity_limits().pull_files
    return None if cut else files


async def _read_manifest(
    run: _Run, path: str, ref: str
) -> ModelGithubHttpResponse | None:
    """The manifest at ``ref``, or None when that ref carries none."""
    response = await run.send(
        manifest_request(run.command.repo, path, ref), allow_not_found=True
    )
    return None if response.status == 404 else response


async def _lab_parity_body(
    run: _Run,
    body: str,
    read_changed: Callable[[], Awaitable[list[str] | None]],
    *,
    base: str,
    head: str,
) -> tuple[str, tuple[str, ...]]:
    """``body`` carrying every statement the changed files require.

    A repository is under lab parity when ``base`` carries the manifest the
    overlay names; any other costs that one read, and with no path configured
    nothing is read. The gate reads the manifest from the merge of head into
    base, so a change that touches it is read at its head. A manifest that
    cannot be read is refused before anything is published.
    """
    path, unconfigured = run.lab_parity_manifest()
    if path is None:
        return body, () if unconfigured is None else (unconfigured,)
    response = await _read_manifest(run, path, base)
    if response is None:
        return body, ()
    changed = await read_changed()
    ref = base
    if changed is not None and path in changed:
        ref = head
        response = await _read_manifest(run, path, head)
        if response is None:
            return body, ()
    content = _str_at(response.body, "content")
    try:
        if content is None or _str_at(response.body, "encoding") != "base64":
            raise ValueError("the manifest content is unreadable")
        text = base64.b64decode("".join(content.split()), validate=True).decode()
        statements = required_statements(text, changed)
    except (binascii.Error, ValueError) as exc:
        raise run.refused(
            EnumRepoWriteRefusal.LAB_PARITY_UNREADABLE,
            f"{path} at {ref}: {exc}; nothing published",
        ) from None
    missing = missing_statements(body, statements)
    if not missing:
        return body, ()
    note = f"lab parity: supplied {len(missing)} manifest statement(s) in the body"
    if changed is None:
        note += " (file list cut short: every uncovered surface is named)"
    return supply_statements(body, missing), (note,)


async def _pr_ready(run: _Run) -> ModelRepoWriteCompleted:
    pr = await run.expect_pr_head()
    already = not bool(pr.get("draft", False))
    if not already:
        await run.send(mark_ready_request(_str_at(pr, "node_id") or ""))
    return run.completed(
        replayed=already,
        html_url=_str_at(pr, "html_url"),
        head_sha=_str_at(pr, "head", "sha"),
    )


async def _pr_close(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    pr = await run.expect_pr_head()
    already = pr.get("state") == "closed"
    if not already:
        await run.send(
            edit_pull_request_request(c.repo, c.pr_number or 0, {"state": "closed"})
        )
    return run.completed(
        replayed=already,
        html_url=_str_at(pr, "html_url"),
        head_sha=_str_at(pr, "head", "sha"),
    )


async def _pr_comment(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    number = c.pr_number or 0
    head_sha: str | None = None
    if c.expected_head_sha is not None:
        head_sha = _str_at(await run.expect_pr_head(), "head", "sha")
    marker = idempotency_marker(c.idempotency_key)
    request: ModelGithubHttpRequest | None = issue_comments_request(
        c.repo, number, per_page=LIST_PAGE_SIZE
    )
    for _page in range(_MARKER_SCAN_PAGES):
        if request is None:
            break
        response = await run.send(request)
        page = (response.body or {}).get("value")
        for comment in page if isinstance(page, list) else []:
            if isinstance(comment, dict) and marker in str(comment.get("body", "")):
                return run.completed(
                    replayed=True,
                    comment_id=_int_at(comment, "id"),
                    html_url=_str_at(comment, "html_url"),
                    head_sha=head_sha,
                )
        request = next_page_request(response)
    created = (
        await run.send(
            create_issue_comment_request(c.repo, number, f"{c.body}\n\n{marker}")
        )
    ).body
    return run.completed(
        comment_id=_int_at(created, "id"),
        html_url=_str_at(created, "html_url"),
        head_sha=head_sha,
    )


async def _pr_thread_reply(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    number = c.pr_number or 0
    head_sha: str | None = None
    if c.expected_head_sha is not None:
        head_sha = _str_at(await run.expect_pr_head(), "head", "sha")
    marker = idempotency_marker(c.idempotency_key)
    request: ModelGithubHttpRequest | None = review_comments_request(
        c.repo, number, per_page=LIST_PAGE_SIZE
    )
    for _page in range(_MARKER_SCAN_PAGES):
        if request is None:
            break
        response = await run.send(request)
        page = (response.body or {}).get("value")
        for comment in page if isinstance(page, list) else []:
            if isinstance(comment, dict) and marker in str(comment.get("body", "")):
                return run.completed(
                    replayed=True,
                    comment_id=_int_at(comment, "id"),
                    html_url=_str_at(comment, "html_url"),
                    head_sha=head_sha,
                )
        request = next_page_request(response)
    created = (
        await run.send(
            create_review_comment_reply_request(
                c.repo, number, c.thread_comment_id or 0, f"{c.body}\n\n{marker}"
            )
        )
    ).body
    return run.completed(
        comment_id=_int_at(created, "id"),
        html_url=_str_at(created, "html_url"),
        head_sha=head_sha,
    )


async def _pr_review_post(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    number = c.pr_number or 0
    head_sha = _str_at(await run.expect_pr_head(), "head", "sha")
    marker = idempotency_marker(c.idempotency_key)
    request: ModelGithubHttpRequest | None = pull_request_reviews_request(
        c.repo, number, per_page=LIST_PAGE_SIZE
    )
    for _page in range(_MARKER_SCAN_PAGES):
        if request is None:
            break
        response = await run.send(request)
        page = (response.body or {}).get("value")
        for review in page if isinstance(page, list) else []:
            if isinstance(review, dict) and marker in str(review.get("body", "")):
                return run.completed(
                    replayed=True,
                    review_id=_int_at(review, "id"),
                    html_url=_str_at(review, "html_url"),
                    head_sha=head_sha,
                )
        request = next_page_request(response)
    created = (
        await run.send(
            create_pull_request_review_request(
                c.repo, number, c.expected_head_sha or "", f"{c.body}\n\n{marker}"
            )
        )
    ).body
    return run.completed(
        review_id=_int_at(created, "id"),
        html_url=_str_at(created, "html_url"),
        head_sha=head_sha,
    )


async def _pr_thread_resolve(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    number = c.pr_number or 0
    thread_id = c.review_thread_id or ""
    head_sha: str | None = None
    if c.expected_head_sha is not None:
        head_sha = _str_at(await run.expect_pr_head(), "head", "sha")
    after: str | None = None
    found: dict[str, object] | None = None
    for _page in range(THREAD_SCAN_PAGES):
        nodes, after = thread_nodes(
            await run.send(threads_page_request(c.repo, number, after))
        )
        found = next(
            (n for n in nodes if isinstance(n, dict) and n.get("id") == thread_id),
            None,
        )
        if found is not None or after is None:
            break
    if found is None:
        raise run.refused(
            EnumRepoWriteRefusal.NOT_FOUND,
            f"review thread {thread_id} is not on {c.repo}#{number}; no mutation sent",
        )
    comments = dict_at(found, "comments").get("nodes")
    comment_list = comments if isinstance(comments, list) else []
    url = _str_at(comment_list[0] if comment_list else None, "url")
    if found.get("isResolved") is True:
        return run.completed(replayed=True, html_url=url, head_sha=head_sha)
    if not has_fix_reply(comment_list):
        raise run.refused(
            EnumRepoWriteRefusal.THREAD_NOT_REPLIED,
            f"review thread {thread_id} on {c.repo}#{number} has no reply from the "
            "fixing lane; reply with pr-thread-reply first; no mutation sent",
        )
    await run.send(resolve_review_thread_request(thread_id))
    return run.completed(html_url=url, head_sha=head_sha)


async def _repo_variable_set(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    name = c.variable_name or ""
    plan = run.variable_plan
    value = plan.value if plan is not None else ""
    response = await run.send(get_variable_request(c.repo, name), allow_not_found=True)
    if response.status == 404:
        await run.send(create_variable_request(c.repo, name, value))
        return run.completed(variable_name=name, variable_digest=variable_digest(value))
    body = response.body or {}
    if body.get("value") == value:
        return run.completed(
            replayed=True,
            variable_name=name,
            variable_digest=variable_digest(value),
        )
    await run.send(update_variable_request(c.repo, name, value))
    return run.completed(variable_name=name, variable_digest=variable_digest(value))


async def _org_secret_set(
    run: _Run, read_value: OrgSecretReader
) -> ModelRepoWriteCompleted:
    plan = run.org_secret_plan
    if plan is None:  # defensive; handle() plans every secret set
        raise ValueError("secret set was run without a plan")

    async def read_and_digest(ref: str) -> SecretStr | None:
        stored = await read_value(ref)
        if stored is not None:
            run.org_secret_digest = org_secret_value_digest(
                run.handler_org_secret_salt, plan.entry.name, stored.get_secret_value()
            )
        return stored

    key_id, updated_at = await apply_org_secret(
        plan,
        send=run.send,
        refuse=run.refused,
        read_value=read_and_digest,
    )
    return run.completed(
        secret_name=plan.entry.name,
        secret_key_id=key_id,
        secret_updated_at=updated_at,
    )


async def _repo_variable_get(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    name = c.variable_name or ""
    plan = run.variable_plan
    response = await run.send(get_variable_request(c.repo, name))
    body = response.body or {}
    value = str(body.get("value", ""))
    in_sync: bool | None = None
    if plan is not None and plan.source_value is not None:
        in_sync = value == plan.source_value
    return run.completed(
        variable_name=name,
        variable_value=value,
        variable_digest=variable_digest(value),
        variable_in_sync=in_sync,
    )


def _label_names(raw: object) -> tuple[str, ...]:
    """The ``name`` of each label object GitHub lists for a runner."""
    if not isinstance(raw, list):
        return ()
    return tuple(
        str(label["name"])
        for label in raw
        if isinstance(label, dict) and label.get("name")
    )


async def _runners_pages(
    run: _Run,
    organization: str,
    page_request: Callable[[str, int], ModelGithubHttpRequest] = list_runners_request,
) -> list[ModelRepoWriteRunner]:
    """Every runner a listing answers with, page after page.

    The default listing is the organization's registered runners; a group's
    members are the same shape. Pages hold 100 runners, and a page holding
    fewer than that ends the paging.
    """
    runners: list[ModelRepoWriteRunner] = []
    page = 1
    while True:
        body = (await run.send(page_request(organization, page))).body or {}
        registered = body.get("runners")
        entries = registered if isinstance(registered, list) else []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            runner_id = _int_at(entry, "id")
            name = entry.get("name")
            if runner_id is None or not isinstance(name, str) or not name:
                continue
            runners.append(
                ModelRepoWriteRunner(
                    id=runner_id,
                    name=name,
                    status=str(entry.get("status", "")),
                    busy=entry.get("busy") is True,
                    labels=_label_names(entry.get("labels")),
                )
            )
        if len(entries) < _RUNNERS_PAGE_SIZE:
            return runners
        page += 1


async def _runner_list(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    organization, _ = split_repository(c.repo)
    return run.completed(runners=tuple(await _runners_pages(run, organization)))


def _exposure_field_faults(meta: dict[str, object]) -> list[str]:
    """Each exposure field the group body is missing or holds with a wrong type.

    ``name`` must be a string and ``allows_public_repositories`` and
    ``restricted_to_workflows`` booleans; the model needs all three to tell an
    exposed group from an unexposed one, so each faulty field is named in the
    refusal instead of filled with a default. The model attribute keeps its
    name ``restricted_to_selected_workflows``; the checked key is the one
    GitHub's REST answer for an organization runner group carries.
    """
    faults: list[str] = []
    for field, kind in (
        ("name", str),
        ("allows_public_repositories", bool),
        ("restricted_to_workflows", bool),
    ):
        if field not in meta:
            faults.append(f"{field} (absent)")
        elif not isinstance(meta[field], kind):
            faults.append(f"{field} (wrong type)")
    return faults


async def _runner_group_get(run: _Run) -> ModelRepoWriteCompleted:
    """One runner group's settings and every repository it is open to.

    The group id is the request's ``runner_group_id``; the repositories are paged
    100 at a time and a shorter page ends the paging. A body that lacks a field
    the model needs is refused, never filled with a default: a half-read group
    must not read as an exposed or an unexposed one.
    """
    c = run.command
    organization, _ = split_repository(c.repo)
    group_id = c.runner_group_id or 0
    meta = (await run.send(get_runner_group_request(organization, group_id))).body or {}
    repositories: list[str] = []
    page = 1
    while True:
        body = (
            await run.send(
                list_runner_group_repositories_request(organization, group_id, page)
            )
        ).body or {}
        listed = body.get("repositories")
        entries = listed if isinstance(listed, list) else []
        repositories.extend(
            str(entry["full_name"])
            for entry in entries
            if isinstance(entry, dict) and entry.get("full_name")
        )
        if len(entries) < _RUNNERS_PAGE_SIZE:
            break
        page += 1
    name = meta.get("name")
    allows_public = meta.get("allows_public_repositories")
    restricted = meta.get("restricted_to_workflows")
    selected = meta.get("selected_workflows")
    if (
        not isinstance(name, str)
        or not isinstance(allows_public, bool)
        or not isinstance(restricted, bool)
    ):
        held = ", ".join(sorted(meta)) or "none"
        raise run.refused(
            EnumRepoWriteRefusal.GITHUB_REFUSED,
            f"runner group {group_id} on {organization} answered a body with "
            + ", ".join(_exposure_field_faults(meta))
            + f"; it held the keys {held}",
        )
    if restricted and not isinstance(selected, list):
        # A restricted group whose pinned list is absent is a half-read group: with no list
        # the verdict would read it as pinning nothing, which can read as unexposed.
        raise run.refused(
            EnumRepoWriteRefusal.GITHUB_REFUSED,
            f"runner group {group_id} on {organization} is restricted to workflows "
            "but answered a body without a selected_workflows list",
        )
    return run.completed(
        runner_group=ModelRepoWriteRunnerGroup(
            id=group_id,
            name=name,
            allows_public_repositories=allows_public,
            restricted_to_workflows=restricted,
            selected_workflows=tuple(
                str(w) for w in (selected if isinstance(selected, list) else ())
            ),
            repositories=tuple(repositories),
        )
    )


async def _group_members(
    run: _Run, organization: str, group_id: int
) -> tuple[ModelRepoWriteRunner, ...]:
    """Every runner in one runner group, as GitHub lists them."""
    return tuple(
        await _runners_pages(
            run,
            organization,
            lambda org, page: list_runner_group_runners_request(org, group_id, page),
        )
    )


async def _runner_group_member_list(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    organization, _ = split_repository(c.repo)
    return run.completed(
        runner_group_members=await _group_members(
            run, organization, c.runner_group_id or 0
        )
    )


async def _runner_group_member_add(run: _Run) -> ModelRepoWriteCompleted:
    """Move one named runner into one runner group and read the members back.

    A runner already in the group is answered replayed with no PUT. GitHub
    answers the PUT with no body, so only the read back shows the move: a
    listing without the runner is a refusal, never a completed move.
    """
    c = run.command
    name = c.runner_name or ""
    group_id = c.runner_group_id or 0
    organization, _ = split_repository(c.repo)
    found = next(
        (
            runner
            for runner in await _runners_pages(run, organization)
            if runner.name == name
        ),
        None,
    )
    if found is None:
        raise run.refused(
            EnumRepoWriteRefusal.NOT_FOUND,
            f"runner {name} is not registered on {organization}; no PUT sent",
        )
    members = await _group_members(run, organization, group_id)
    if any(member.id == found.id for member in members):
        return run.completed(
            replayed=True,
            runner_name=name,
            runner_moved=False,
            runner_group_members=members,
        )
    await run.send(add_runner_to_group_request(organization, group_id, found.id))
    members = await _group_members(run, organization, group_id)
    if all(member.id != found.id for member in members):
        raise run.refused(
            EnumRepoWriteRefusal.GITHUB_REFUSED,
            f"runner {name} is not listed in runner group {group_id} on "
            f"{organization} after the PUT",
        )
    return run.completed(
        runner_name=name, runner_moved=True, runner_group_members=members
    )


async def _runner_remove(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    name = c.runner_name or ""
    organization, _ = split_repository(c.repo)
    found = next(
        (
            runner
            for runner in await _runners_pages(run, organization)
            if runner.name == name
        ),
        None,
    )
    if found is None:
        # No registration of that name: the asked-for state already holds, so
        # the answer is replayed and no DELETE is sent.
        return run.completed(replayed=True, runner_name=name, runner_removed=False)
    if found.status == "online" or found.busy:
        raise run.refused(
            EnumRepoWriteRefusal.RUNNER_ONLINE,
            f"runner {name} on {organization} is "
            f"{'busy' if found.busy else found.status}; only an offline, idle "
            "runner may be removed; no DELETE sent",
        )
    await run.send(delete_runner_request(organization, found.id))
    return run.completed(runner_name=name, runner_removed=True)


async def _pr_label(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    number = c.pr_number or 0
    pr = await run.expect_pr_head()
    labels = pr.get("labels")
    current = {
        name
        for label in (labels if isinstance(labels, list) else [])
        if isinstance(label, dict) and isinstance(name := label.get("name"), str)
    }
    to_add = [label for label in (c.add_labels or ()) if label not in current]
    to_remove = [label for label in (c.remove_labels or ()) if label in current]
    if to_add:
        await run.send(add_labels_request(c.repo, number, to_add))
    for label in to_remove:
        await run.send(remove_label_request(c.repo, number, label))
    return run.completed(
        replayed=not (to_add or to_remove),
        html_url=_str_at(pr, "html_url"),
        head_sha=_str_at(pr, "head", "sha"),
    )


def _check_run_create_request(c: ModelRepoWriteRequest) -> ModelGithubHttpRequest:
    body: dict[str, object] = {
        "name": c.name,
        "head_sha": c.head_sha,
        "status": c.status,
    }
    if c.conclusion is not None:
        body["conclusion"] = c.conclusion
    if c.output is not None:
        body["output"] = c.output.model_dump(mode="json")
    return ModelGithubHttpRequest(
        method="POST", path=f"/repos/{c.repo}/check-runs", body=body
    )


async def _check_run_create(run: _Run) -> ModelRepoWriteCompleted:
    created = (await run.send(_check_run_create_request(run.command))).body
    return run.completed(
        check_run_id=_int_at(created, "id"),
        html_url=_str_at(created, "html_url"),
        head_sha=_str_at(created, "head_sha"),
    )


def _commit_status_create_request(c: ModelRepoWriteRequest) -> ModelGithubHttpRequest:
    return commit_status_request(
        c.repo,
        c.commit_sha or "",
        state=c.status_state or "",
        context=c.status_context or "",
        target_url=c.status_target_url or "",
        description=c.status_description,
    )


async def _commit_status_create(run: _Run) -> ModelRepoWriteCompleted:
    created = (await run.send(_commit_status_create_request(run.command))).body
    return run.completed(
        commit_status_id=_int_at(created, "id"),
        html_url=_str_at(created, "url"),
        head_sha=run.command.commit_sha,
    )


async def _required_context_apply(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    branch, context = c.protected_branch or "", c.required_context or ""
    current = (await run.send(read_required_checks_request(c.repo, branch))).body or {}
    raw = current.get("checks")
    checks = [
        entry
        for entry in (raw if isinstance(raw, list) else [])
        if isinstance(entry, dict)
    ]
    legacy = current.get("contexts")
    named = {entry.get("context") for entry in checks} | {
        name
        for name in (legacy if isinstance(legacy, list) else [])
        if isinstance(name, str)
    }
    if context in named:
        return run.completed(replayed=True, required_context_applied=False)
    await run.send(add_required_context_request(c.repo, branch, context))
    return run.completed(required_context_applied=True)


async def _workflow_dispatch(run: _Run) -> ModelRepoWriteCompleted:
    c = run.command
    ref = c.ref or ""
    await run.expect_branch_tip(ref)
    await run.send(workflow_dispatch_request(c.repo, c.workflow or "", ref, c.inputs))
    return run.completed(head_sha=c.expected_head_sha)


def planned_requests(
    request: ModelRepoWriteRequest,
    secret_plan: ModelOrgSecretPlan | None = None,
    *,
    draft: bool = True,
) -> tuple[ModelGithubHttpRequest, ...]:
    """The requests an enforce run would send, before any answer is known.

    A request that depends on an answer (the PR's node id for a GraphQL
    mutation) carries a placeholder; a read that would find the write already
    done is listed, and the write after it is listed too.
    """
    c = request
    n = c.pr_number or 0
    op = c.operation
    tip = (
        [
            git_ref_request(
                c.repo,
                (c.head if op is EnumRepoWriteOperation.PR_CREATE else c.ref) or "",
            )
        ]
        if c.expected_head_sha is not None
        and op
        in (EnumRepoWriteOperation.PR_CREATE, EnumRepoWriteOperation.WORKFLOW_DISPATCH)
        else []
    )
    if op is EnumRepoWriteOperation.REPO_VARIABLE_SET:
        return (get_variable_request(c.repo, c.variable_name or ""),)
    if op is EnumRepoWriteOperation.REPO_VARIABLE_GET:
        return (get_variable_request(c.repo, c.variable_name or ""),)
    if op in (
        EnumRepoWriteOperation.RUNNER_LIST,
        EnumRepoWriteOperation.RUNNER_REMOVE,
    ):
        # A remove reads the registrations first, to find the id and check the
        # runner is offline and idle; the DELETE it may send is only known
        # after that read answers.
        return (list_runners_request(split_repository(c.repo)[0], 1),)
    if op is EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_LIST:
        return (
            list_runner_group_runners_request(
                split_repository(c.repo)[0], c.runner_group_id or 0, 1
            ),
        )
    if op is EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_ADD:
        # The PUT is only known after the runner's id and the members are read.
        organization = split_repository(c.repo)[0]
        return (
            list_runners_request(organization, 1),
            list_runner_group_runners_request(organization, c.runner_group_id or 0, 1),
        )
    if secret_plan is not None:
        return (
            planned_repo_secret_requests(secret_plan.entry)
            if isinstance(secret_plan.entry, ModelRepoSecretSetEntry)
            else planned_org_secret_requests(secret_plan.entry)
        )
    if op is EnumRepoWriteOperation.RUNNER_GROUP_GET:
        # The repositories read follows the group read; its first page is only
        # known to be needed once the group answers, so a plan shows the group read.
        return (
            get_runner_group_request(
                split_repository(c.repo)[0], c.runner_group_id or 0
            ),
        )
    if op is EnumRepoWriteOperation.PR_LABEL:
        return (
            pull_request_request(c.repo, n),
            *(
                (add_labels_request(c.repo, n, list(c.add_labels)),)
                if c.add_labels
                else ()
            ),
            *(
                remove_label_request(c.repo, n, label)
                for label in c.remove_labels or ()
            ),
        )
    if op is EnumRepoWriteOperation.PR_CREATE:
        return (
            *tip,
            open_pulls_for_head_request(c.repo, c.head or ""),
            create_pull_request_request(
                c.repo,
                title=c.title or "",
                head=c.head or "",
                base=c.base or "",
                body=c.body or "",
                draft=draft,
            ),
        )
    if op is EnumRepoWriteOperation.CHECK_RUN_CREATE:
        return (_check_run_create_request(c),)
    if op is EnumRepoWriteOperation.COMMIT_STATUS_CREATE:
        return (_commit_status_create_request(c),)
    if op is EnumRepoWriteOperation.REQUIRED_CONTEXT_APPLY:
        # The PATCH follows the read of the branch's current checks; a plan shows the read.
        return (read_required_checks_request(c.repo, c.protected_branch or ""),)
    if op is EnumRepoWriteOperation.WORKFLOW_DISPATCH:
        return (
            *tip,
            workflow_dispatch_request(c.repo, c.workflow or "", c.ref or "", c.inputs),
        )
    if op is EnumRepoWriteOperation.PR_COMMENT:
        read = [pull_request_request(c.repo, n)] if c.expected_head_sha else []
        return (
            *read,
            issue_comments_request(c.repo, n, per_page=LIST_PAGE_SIZE),
            create_issue_comment_request(
                c.repo, n, f"{c.body}\n\n{idempotency_marker(c.idempotency_key)}"
            ),
        )
    if op is EnumRepoWriteOperation.PR_THREAD_REPLY:
        read = [pull_request_request(c.repo, n)] if c.expected_head_sha else []
        return (
            *read,
            review_comments_request(c.repo, n, per_page=LIST_PAGE_SIZE),
            create_review_comment_reply_request(
                c.repo,
                n,
                c.thread_comment_id or 0,
                f"{c.body}\n\n{idempotency_marker(c.idempotency_key)}",
            ),
        )
    if op is EnumRepoWriteOperation.PR_REVIEW_POST:
        return (
            pull_request_request(c.repo, n),
            pull_request_reviews_request(c.repo, n, per_page=LIST_PAGE_SIZE),
            create_pull_request_review_request(
                c.repo,
                n,
                c.expected_head_sha or "",
                f"{c.body}\n\n{idempotency_marker(c.idempotency_key)}",
            ),
        )
    if op is EnumRepoWriteOperation.PR_THREAD_RESOLVE:
        read = [pull_request_request(c.repo, n)] if c.expected_head_sha else []
        return (
            *read,
            threads_page_request(c.repo, n, None),
            resolve_review_thread_request(c.review_thread_id or ""),
        )
    read_pr = pull_request_request(c.repo, n)
    if op is EnumRepoWriteOperation.PR_READY:
        return (read_pr, mark_ready_request(_PLANNED_NODE_ID))
    if op is EnumRepoWriteOperation.PR_CLOSE:
        return (read_pr, edit_pull_request_request(c.repo, n, {"state": "closed"}))
    fields = {
        k: v
        for k, v in (("title", c.title), ("body", c.body), ("base", c.base))
        if v is not None
    }
    planned: list[ModelGithubHttpRequest] = [read_pr]
    if fields:
        planned.append(edit_pull_request_request(c.repo, n, dict(fields)))
    if c.draft is True:
        planned.append(convert_to_draft_request(_PLANNED_NODE_ID))
    elif c.draft is False:
        planned.append(mark_ready_request(_PLANNED_NODE_ID))
    return tuple(planned)


__all__: list[str] = [
    "HandlerGithubRepoWriteEffect",
    "idempotency_marker",
    "planned_requests",
]
