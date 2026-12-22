# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the closer reads and writes: node_linear_ticket_write_effect (tickets, comments, state), dod_verify (checks), the floor_integration_rows projection (readings).

Each source is behind :class:`ProtocolSprintCloserSources` so the workflow test can run with a fake.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Protocol, cast

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.handlers.floor_projection.integration_rows import (
    newest_pass,
    read_integration_publications,
)
from omnimarket.handlers.overlay_store.bus_opener import workspace_root
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.ticket.acceptance_bindings import (
    accepted_bindings,
    binding_label,
)
from omnimarket.handlers.ticket.closer_verification import (
    merged_subject_refusal,
    verified_contract_refusal,
    watcher_conflicts,
)
from omnimarket.handlers.ticket.gateway_open_prs import GatewayOpenPullRequests
from omnimarket.handlers.ticket.ticket_reply import completed_result
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.floor_projection import ModelFloorProjectionReadOverlay
from omnimarket.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
)
from omnimarket.models.model_repo_merged import validate_git_sha
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
    merged_from_watcher,
    open_prs,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    merged_from_subjects,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
    read_watcher_state,
    watcher_state_path,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import criteria_revision
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_decision import (
    FINGERPRINT_PREFIX,
    SprintCloserDecision,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumCloserAction,
    ModelCheckResult,
    ModelSprintCloserPlan,
    ModelTicketEvidence,
    ModelTicketOutcome,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    TicketBusCallError,
    bus_ticket_call,
)
from omnimarket.protocols.protocol_ticket_write_call import (
    ProtocolTicketWriteCall,
)

_CRITERION = re.compile(r"^\s*[-*]\s*\[( |x|X)\]\s*\**\s*(AC\d+)\b", re.MULTILINE)
_FP = re.compile(re.escape(FINGERPRINT_PREFIX) + r"([0-9a-f]{16})")


def parse_criteria(description: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """AC labels on checkbox lines, and those ticked. A label repeated in the text counts once."""
    labels: list[str] = []
    ticked: list[str] = []
    for mark, raw in _CRITERION.findall(description or ""):
        label = binding_label(raw)
        if label not in labels:
            labels.append(label)
        if mark.lower() == "x" and label not in ticked:
            ticked.append(label)
    return tuple(labels), tuple(ticked)


def last_fingerprint(comment_bodies: list[str]) -> str | None:
    """The newest closer fingerprint among the comments (newest first)."""
    for body in comment_bodies:
        m = _FP.search(body or "")
        if m:
            return m.group(1)
    return None


def map_dod_checks(
    state: dict[str, object],
) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
    """dod_verify's state JSON -> (contract ref, contract error, checks). verified is a pass, failed a fail."""
    raw = state.get("checks")
    checks: list[ModelCheckResult] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", ""))
        # A verified verdict already passed the shared tally check. Its
        # provenance and excluded rows neither discharge nor veto a criterion.
        if state.get("status") == EnumDodVerifyStatus.VERIFIED and (
            item.get("is_disposition") or status != EnumEvidenceCheckStatus.VERIFIED
        ):
            continue
        mapped = {"verified": EnumCheckStatus.PASS, "failed": EnumCheckStatus.FAIL}.get(
            status, EnumCheckStatus.NOT_RUN
        )
        detail = " ".join(str(item.get("message") or "").split())[:300]
        checks.append(
            ModelCheckResult(
                evidence_id=str(item.get("evidence_id", "")),
                status=mapped,
                binds=accepted_bindings(item),
                detail="" if mapped is EnumCheckStatus.PASS else detail,
            )
        )
    if checks and all(c.evidence_id == "contract" for c in checks):
        # dod_verify found no contract to run: its checks are absent, not failing.
        return None, checks[0].detail or "dod_verify found no contract", ()
    repo = state.get("contract_repository")
    sha = str(state.get("contract_commit_sha") or "")[:12]
    path = state.get("contract_repo_path")
    ref = f"{repo}@{sha}:{path}" if repo else None
    return ref, None, tuple(checks)


def read_seen_running(
    ticket_id: str,
    publications: Sequence[bytes] | None,
    *,
    now: datetime,
    max_age_s: int,
) -> tuple[str, ...]:
    """Rows of the newest integration pass that read ``running`` and whose title names the ticket.

    The publications are what the floor_integration_rows snapshot topic holds, read from the bus; with none read the
    closer sees no readings and leaves tickets open. No ledger file or host-declared reader feeds this.
    """
    newest = newest_pass(publications or ())
    if newest is None or not 0 <= (now - newest.as_of).total_seconds() <= max_age_s:
        return ()
    pattern = re.compile(rf"\b{re.escape(ticket_id)}\b(?!\d)")
    return tuple(
        f"integration row {row.get('key')}"
        for row in newest.rows
        if row.get("state") == "running" and pattern.search(str(row.get("title", "")))
    )


class ProtocolSprintCloserSources(Protocol):
    def list_ticket_ids(self, plan: ModelSprintCloserPlan) -> list[str]: ...

    def run_ticket(
        self, plan: ModelSprintCloserPlan, ticket_id: str
    ) -> ModelTicketOutcome: ...


NODE_ID = "node_linear_ticket_write_effect"
CLOSED_STATES = frozenset({"Done", "Canceled", "Cancelled", "Duplicate"})
STATE_FILE = "closer-comments.json"


class ProtocolNodeRunner(Protocol):
    def __call__(self, payload: dict[str, object]) -> dict[str, object]: ...


@dataclass(frozen=True)
class LinearIssue:
    """One ticket as the write node's read answers it, plus the closer's own last comment body."""

    identifier: str
    title: str
    description: str
    state: str
    assignee: str | None
    comment_bodies: tuple[str, ...] = ()
    child_count: int | None = (
        None  # None where the write node's read does not answer it
    )

    @property
    def closed(self) -> bool:
        return self.state in CLOSED_STATES


@dataclass
class BusTicketCall:
    """Sends each Linear request to node_linear_ticket_write_effect over the event bus and returns its result.

    The request rides the node's contract command topic and the call waits for the one terminal event that names it
    (the scheduled closer's ``bus_ticket_call``, the transport ``onex ticket`` uses). The node runs inside the runtime
    that hosts it and resolves its own secrets: this process holds no store identity, no Linear key and no in-process
    copy of the node. A failed terminal raises with the node's reason and finding codes, never a Linear error text; a
    missing terminal or an unopenable bus raises too, as an unknown outcome to read before retrying.
    """

    bus_lane: str = "dev"
    lane: str = "sprint-closer-workflow"
    timeout_seconds: float = 90.0
    call: ProtocolTicketWriteCall | None = None

    def _call(self) -> ProtocolTicketWriteCall:
        if self.call is not None:
            return self.call
        return bus_ticket_call(bus_lane=self.bus_lane, timeout_s=self.timeout_seconds)

    def __call__(self, payload: dict[str, object]) -> dict[str, object]:
        request = ModelTicketWriteRequest.model_validate(
            {
                **payload,
                "correlation_id": uuid.uuid4(),
                "requested_by_lane": self.lane,
            }
        )
        try:
            terminal = self._call()(request)
        except TicketBusCallError as exc:
            raise RuntimeError(
                f"{NODE_ID} {payload.get('operation')}: {exc} (unknown outcome; read before retrying)"
            ) from None
        body = cast(dict[str, object], terminal.payload)
        if terminal.failed or body.get("outcome") != "completed":
            raise RuntimeError(
                f"{NODE_ID} {payload.get('operation')} failed: {body.get('reason')} "
                f"{body.get('finding_codes')}"
            )
        result = completed_result(request, terminal)
        if result is None:
            raise RuntimeError(
                f"{NODE_ID} {request.operation.value}: incomplete or mismatched completion"
            )
        return result.model_dump(mode="json")


@dataclass
class LinearTicketNode:
    """Every Linear read and write of the closer, as a request to node_linear_ticket_write_effect.

    The node answers state, title, description and assignee; it has no comment history, so the closer keeps the body
    of its own last comment per ticket in ``state_dir`` and the fingerprint rule reads that.
    """

    run: ProtocolNodeRunner
    state_dir: Path

    def _request(
        self, operation: str, ticket_id: str, **fields: object
    ) -> dict[str, object]:
        digest = hashlib.sha256(
            json.dumps(fields, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        if operation == "read":
            digest = uuid.uuid4().hex
        return self.run(
            {
                "operation": operation,
                "ticket_id": ticket_id,
                "idempotency_key": f"{ticket_id}:{operation}:{digest}",
                **fields,
            }
        )

    def _comments(self) -> dict[str, str]:
        path = self.state_dir / STATE_FILE
        if not path.is_file():
            return {}
        return cast(dict[str, str], json.loads(path.read_text(encoding="utf-8")))

    def open_issue_ids(self, project_id: str) -> list[str]:
        out = self.run(
            {
                "operation": "list_open",
                "project": project_id,
                "idempotency_key": f"{project_id}:list_open",
            }
        )
        return sorted(str(i) for i in cast(list[object], out["candidate_ids"]))

    def read_issue(self, ticket_id: str) -> LinearIssue:
        out = self._request("read", ticket_id)
        last = self._comments().get(ticket_id)
        return LinearIssue(
            identifier=str(out["ticket_id"]),
            title=str(out.get("title") or ""),
            description=str(out.get("description_body") or ""),
            state=str(out.get("ticket_status") or ""),
            assignee=str(out["assignee"]) if out.get("assignee") else None,
            comment_bodies=(last,) if last else (),
            child_count=(
                int(str(out["child_count"]))
                if out.get("child_count") is not None
                else None
            ),
        )

    def comment(self, ticket_id: str, body: str) -> None:
        self._request("comment", ticket_id, body=body)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        comments = self._comments()
        comments[ticket_id] = body
        (self.state_dir / STATE_FILE).write_text(
            json.dumps(comments, sort_keys=True), encoding="utf-8"
        )

    def set_done(self, ticket_id: str) -> None:
        self._request("transition", ticket_id, state="Done")
        # A replayed transition may predate a reopen. Only a fresh read can
        # confirm the current state. Leave an uncertain write for reconciliation.
        current = self._request("read", ticket_id)
        if (
            current.get("ticket_id") != ticket_id
            or current.get("ticket_status") != "Done"
        ):
            raise RuntimeError(
                f"{NODE_ID} {ticket_id}: Done not confirmed by fresh read"
            )


def _read_history(clone: Path, deadline: float, *args: str) -> str | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        result = subprocess.run(
            ["git", "--no-lazy-fetch", "--no-replace-objects", *args],
            cwd=clone,
            capture_output=True,
            text=True,
            check=False,
            env=scrub_git_location_env(),
            timeout=remaining,
        )
    except subprocess.TimeoutExpired:
        return None
    return result.stdout if result.returncode == 0 else None


def _product_merge(
    root: Path,
    scope: ModelCloseoutScopeOverlay,
    timeout: float,
    read_watcher: Callable[[], Mapping[str, object] | None],
    ticket_id: str,
) -> tuple[str, str] | None:
    """Read the latest ticket squash on each product's default branch, under one deadline.

    Candidate discovery can skip a clone or accept a mention in the commit body.
    Authorization needs a complete read and a unique product independent of the verdict.
    """
    deadline = time.monotonic() + timeout
    products = set(scope.contract_repos or scope.default_branches())
    found: tuple[str, str] | None = None
    history: dict[str, str] = {}
    for item in scope.pr_repositories:
        if item.name not in products:
            continue
        products.remove(item.name)
        clone = clone_path(root, item)
        if not (clone / ".git").exists():
            return None
        log = _read_history(
            clone,
            deadline,
            "log",
            "--first-parent",
            "--format=%H%x09%s",
            f"refs/remotes/origin/{item.default_branch}",
            "--",
        )
        if not log:
            return None
        # A shallow boundary looks like a root to git log. Read the raw commit
        # at the end of this same walk, including for linked worktrees. Other
        # branches' shallow boundaries have no bearing on this ancestry.
        rows = log.rstrip("\n").split("\n")
        try:
            last = validate_git_sha(rows[-1].partition("\t")[0])
        except ValueError:
            return None
        raw = _read_history(clone, deadline, "cat-file", "commit", last)
        header, split, _ = (raw or "").partition("\n\n")
        if not split or not header.startswith("tree ") or "\nparent " in header:
            return None
        for row in rows:
            sha, separator, subject = row.partition("\t")
            if not separator:
                return None
            if ticket_id not in subject:
                continue
            keys = merged_from_subjects(item.name, (subject,), scope).get(ticket_id)
            if not keys:
                continue
            if (found and found[0] != str(clone)) or keys[0] in history:
                return None
            try:
                history[keys[0]] = validate_git_sha(sha)
            except ValueError:
                return None
            # The first-parent log is newest first.
            if found is None:
                found = str(clone), sha
    if products or not found or watcher_conflicts(ticket_id, read_watcher(), history):
        return None
    return found


@dataclass
class DodVerifyCall:
    """Runs node_dod_verify as a process, first from the registry root, then from the contract's own clone."""

    home_root: Path
    python: str = sys.executable
    extra_pythonpath: str | None = None
    timeout_seconds: int = 900
    scope: ModelCloseoutScopeOverlay | None = None
    locate_merge: Callable[[str], tuple[str, str] | None] | None = None

    NO_CONTRACT = "no contract"

    @staticmethod
    def _missing_contract(state: ModelDodVerifyState) -> bool:
        """Recognize only the two unbound CONTRACT_MISSING results emitted by dod_verify."""
        if (
            len(state.checks) != 1
            or state.checks[0].evidence_id != "contract"
            or state.contract_source not in (None, EnumDodContractSource.UNBOUND)
            or any(
                field is not None
                for field in (
                    state.contract_repository,
                    state.contract_commit_sha,
                    state.contract_repo_path,
                    state.contract_revision,
                )
            )
        ):
            return False
        check = state.checks[0]
        if state.status is EnumDodVerifyStatus.SKIPPED:
            return check.status is EnumEvidenceCheckStatus.SKIPPED and (
                state.error_message or ""
            ).startswith("CONTRACT_MISSING:")
        message = check.message or ""
        return (
            state.status is EnumDodVerifyStatus.FAILED
            and check.status is EnumEvidenceCheckStatus.FAILED
            and message.startswith("CONTRACT_MISSING:")
            and f"contracts/{state.ticket_id}.yaml" in message
            and state.error_message == f"EVIDENCE_CHECK_FAILED: contract: {message}"
        )

    @staticmethod
    def _verdict_error(state: ModelDodVerifyState, returncode: int) -> str | None:
        if returncode == 1 and DodVerifyCall._missing_contract(state):
            return DodVerifyCall.NO_CONTRACT
        if state.status is EnumDodVerifyStatus.VERIFIED and returncode == 0:
            # This caller uses --dry-run to suppress publication, not the checks.
            # A second invocation cannot replace an unbound first verdict.
            reason = verified_contract_refusal(state, publish_required=False)
            return f"dod_verify contract mismatch: {reason}" if reason else None
        if (
            state.status is EnumDodVerifyStatus.FAILED
            and returncode == 1
            and any(c.status is EnumEvidenceCheckStatus.FAILED for c in state.checks)
        ):
            return None  # Keep actual failures for the evidence comment.
        return f"dod_verify returned {state.status.value} with exit {returncode}"

    def _run(
        self, ticket_id: str, cwd: Path
    ) -> tuple[ModelDodVerifyState | None, str | None]:
        env = dict(os.environ)
        correlation_id = uuid.uuid4()
        # The hosted verifier refuses without the overlay's DOD_VERIFY_START_BUDGET_S
        # (no default); this copy of the runtime's environment carries it to the child.
        if self.extra_pythonpath:
            env["PYTHONPATH"] = self.extra_pythonpath
        proc = subprocess.run(
            [
                self.python,
                "-m",
                "omnimarket.nodes.node_dod_verify",
                "--ticket-id",
                ticket_id,
                "--correlation-id",
                str(correlation_id),
                "--execution-audience",
                "local_done_gate",
                "--dry-run",
            ],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        # With an evidence root the CLI appends one receipt notice to the JSON.
        output = re.sub(
            rf"\nReceipt written to: [^\r\n]+/{re.escape(ticket_id)}/dod_report\.json\n?\Z",
            "",
            proc.stdout,
        )
        try:
            state = ModelDodVerifyState.model_validate_json(output)
        except ValueError:
            return None, f"dod_verify exited {proc.returncode} with no result"
        if state.ticket_id != ticket_id or state.correlation_id != correlation_id:
            return None, "dod_verify ticket or correlation mismatch"
        if not state.checks:
            return None, "dod_verify reported no checks"
        error = self._verdict_error(state, proc.returncode)
        return (None, error) if error else (state, None)

    def run(
        self, ticket_id: str, *, description: str = ""
    ) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
        try:
            state, error = self._run(ticket_id, self.home_root)
            if state is None:
                return None, error, ()
            # Never turn a basename from the returned contract into a checkout.
            # The scope owns both the qualified repository and its location.
            repo = state.contract_repository
            repositories: dict[str, str] = {}
            clone = None
            if repo:
                scope = self.scope or load_scope_overlay()
                repositories = {
                    str(
                        clone_path(self.home_root, item)
                    ): f"{scope.github_owner}/{item.name}"
                    for item in scope.pr_repositories
                }
                if len(repositories) != len(scope.pr_repositories):
                    return None, "dod_verify ambiguous repository for a scope clone", ()
                matches = [
                    Path(path)
                    for path, name in repositories.items()
                    if name.casefold() == repo.casefold()
                ]
                if len(matches) != 1:
                    return None, "dod_verify repository outside the declared scope", ()
                clone = matches[0]
            if clone is not None and clone.is_dir():
                original = state
                state, error = self._run(ticket_id, clone)
                if state is None:
                    return None, f"dod_verify in {clone.name}: {error}", ()
                subject = {
                    "contract_source",
                    "contract_repository",
                    "contract_commit_sha",
                    "contract_repo_path",
                    "contract_revision",
                    "criteria_revision",
                }
                if state.model_dump(include=subject) != original.model_dump(
                    include=subject
                ):
                    return None, "dod_verify contract identity mismatch", ()
            if state.status is EnumDodVerifyStatus.VERIFIED:
                # Agreement between two invocations cannot establish which
                # repository and commit delivered this ticket's work.
                merge = self.locate_merge(ticket_id) if self.locate_merge else None
                refusal = merged_subject_refusal(
                    merge,
                    repositories,
                    contract_repository=state.contract_repository,
                    head_revision=state.contract_commit_sha,
                )
                if refusal:
                    return None, f"dod_verify contract mismatch: {refusal}", ()
        except subprocess.TimeoutExpired:
            return None, f"dod_verify timed out after {self.timeout_seconds}s", ()
        except (OSError, UnicodeError) as exc:
            return None, f"dod_verify unreadable: {type(exc).__name__}", ()
        if (
            state.status is EnumDodVerifyStatus.VERIFIED
            and state.criteria_revision
            and state.criteria_revision != criteria_revision(description)
        ):
            return None, "dod_verify acceptance criteria mismatch", ()
        ref, _, checks = map_dod_checks(state.model_dump(mode="json"))
        return ref, None, checks


@dataclass
class LiveSprintCloserSources:
    """The production sources: Linear for tickets and writes, dod_verify for checks, the integration projection for readings."""

    linear: LinearTicketNode
    dod: DodVerifyCall
    open_prs: GatewayOpenPullRequests
    ticket_timeout_s: float = BusTicketCall.timeout_seconds
    # Reads what the floor_integration_rows snapshot topic holds; None where the host declares no projection read.
    integration_rows: Callable[[], Sequence[bytes]] | None = None
    # The current PR watcher state, None when it cannot be read as current; None reader: the PR facts stay unread.
    pr_state: Callable[[], Mapping[str, object] | None] | None = None
    overlay: ModelCloseoutScopeOverlay | None = None
    integration_max_age_s: int | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    def _running_rows(self, ticket_id: str) -> tuple[str, ...]:
        if self.integration_rows is None or self.integration_max_age_s is None:
            return ()
        return read_seen_running(
            ticket_id,
            self.integration_rows(),
            now=self.clock(),
            max_age_s=self.integration_max_age_s,
        )

    def _pr_facts(
        self, ticket_id: str
    ) -> tuple[tuple[str, ...] | None, tuple[str, ...]]:
        """The merged and open PRs naming the ticket; merged is None when the watcher state was not read."""
        state = self.pr_state() if self.pr_state and self.overlay else None
        if state is None or self.overlay is None:
            return None, ()
        merged = merged_from_watcher(state).get(ticket_id, [])
        opened = open_prs(state, self.overlay).get(ticket_id, [])
        return tuple(sorted(set(merged))), tuple(sorted(set(opened)))

    def list_ticket_ids(self, plan: ModelSprintCloserPlan) -> list[str]:
        if plan.ticket_ids:
            return list(plan.ticket_ids)
        return self.linear.open_issue_ids(plan.project_id)

    def run_ticket(
        self, plan: ModelSprintCloserPlan, ticket_id: str
    ) -> ModelTicketOutcome:
        deadline = time.monotonic() + plan.activity_timeout_seconds
        issue = self.linear.read_issue(ticket_id)
        name = issue.assignee
        criteria, ticked = parse_criteria(issue.description)
        bodies = list(issue.comment_bodies)  # newest first
        if issue.closed:
            return ModelTicketOutcome(
                ticket_id=ticket_id,
                assignee=name,
                verdict="leave",
                action=EnumCloserAction.NO_CHANGE,
                missing=(f"already {issue.state}",),
                dry_run=plan.dry_run,
            )
        contract_ref, contract_error, checks = self.dod.run(
            ticket_id, description=issue.description
        )
        if not checks and contract_error != DodVerifyCall.NO_CONTRACT:
            return ModelTicketOutcome(
                ticket_id=ticket_id,
                assignee=name,
                verdict="leave",
                action=EnumCloserAction.NO_CHANGE,
                missing=(contract_error or "dod_verify reported no checks",),
                dry_run=plan.dry_run,
            )
        merged_prs, open_pr_ids = self._pr_facts(ticket_id)
        evidence = ModelTicketEvidence(
            ticket_id=ticket_id,
            title=issue.title,
            state=issue.state,
            assignee=name,
            is_collaborator=not plan.owner_assignees
            or (name is not None and name not in plan.owner_assignees),
            criteria=criteria,
            criteria_ticked=ticked,
            contract_ref=contract_ref,
            contract_error=contract_error,
            checks=checks,
            seen_running=() if checks else self._running_rows(ticket_id),
            merged_prs=merged_prs,
            open_prs=open_pr_ids,
            child_count=issue.child_count,
        )
        decision = SprintCloserDecision(plan.actor, last_fingerprint(bodies)).handle(
            evidence
        )
        if not plan.dry_run and decision.action is EnumCloserAction.SET_DONE:
            # Reserve the transition and independent read, and the evidence
            # comment when present. Never start a partial write on a held ticket.
            reserve = self.ticket_timeout_s * (2 + int(bool(decision.comment)))
            hold = self.open_prs.hold_before_done(
                ticket_id, lambda: deadline - time.monotonic() - reserve
            )
            if hold:
                return ModelTicketOutcome(
                    ticket_id=ticket_id,
                    assignee=name,
                    verdict="leave",
                    action=EnumCloserAction.NO_CHANGE,
                    missing=(hold,),
                    dry_run=plan.dry_run,
                )
        commented = False
        state_set: str | None = None
        if not plan.dry_run and decision.comment:
            self.linear.comment(ticket_id, decision.comment)
            commented = True
        if not plan.dry_run and decision.action is EnumCloserAction.SET_DONE:
            self.linear.set_done(ticket_id)
            state_set = "Done"
        return ModelTicketOutcome(
            ticket_id=ticket_id,
            assignee=name,
            verdict=decision.eligibility.verdict,
            action=decision.action,
            missing=decision.eligibility.missing,
            evidence=decision.eligibility.evidence,
            commented=commented,
            state_set=state_set,
            dry_run=plan.dry_run,
        )


def _integration_max_age(
    declared: Mapping[str, str], store: ProtocolOverlayStore | None
) -> int | None:
    """Use the floor reader's stored age policy. No policy means no running evidence."""
    try:
        floor = load_store_setting(
            declared["overlay_id"],
            ModelFloorProjectionReadOverlay,
            store=store,
        )
    except NodeOverlayError:
        return None
    spec = floor.projections.get(declared["projection_id"])
    return spec.max_age_s if spec is not None else None


def live_sources_from_env(
    home_root: Path,
    *,
    open_prs: Callable[[ModelCloseoutScopeOverlay], GatewayOpenPullRequests],
    settings_store: ProtocolOverlayStore | None = None,
) -> LiveSprintCloserSources:
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    contract = yaml.safe_load(text)

    def _contract_default(name: str) -> str:
        """The default declared by this node for an existing environment dependency."""
        entry = contract["env_dependencies"][name]
        return str(entry["default"])

    def setting(name: str) -> str:
        return os.environ.get(name, "").strip() or _contract_default(name)

    topic = setting("ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_TOPIC")
    bus_lane = setting("ONEX_SPRINT_CLOSER_BUS_LANE")
    bootstrap = os.environ.get("ONEX_SPRINT_CLOSER_KAFKA_BOOTSTRAP", "").strip() or None
    window_s = float(setting("ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_WINDOW_S"))
    state_dir = Path(
        os.environ.get(
            "ONEX_SPRINT_CLOSER_STATE_DIR",
            str(home_root / ".onex_state" / "sprint-closer"),
        )
    )

    def read_rows() -> Sequence[bytes]:
        return read_integration_publications(
            topic=topic,
            bus_lane=bus_lane,
            kafka_bootstrap=bootstrap,
            root=workspace_root(os.environ),
            window_s=window_s,
            group_prefix="node_sprint_closer_effect.integration_rows",
        )

    overlay = load_scope_overlay()
    watcher_path = watcher_state_path(home_root)

    def read_pr_state() -> Mapping[str, object] | None:
        state, _why = read_watcher_state(watcher_path, datetime.now(UTC), overlay)
        return state

    ticket_call = BusTicketCall()
    return LiveSprintCloserSources(
        linear=LinearTicketNode(ticket_call, state_dir),
        open_prs=open_prs(overlay),
        ticket_timeout_s=ticket_call.timeout_seconds,
        dod=DodVerifyCall(
            home_root=home_root,
            scope=overlay,
            locate_merge=partial(
                _product_merge,
                home_root,
                overlay,
                contract["sprint_closer"]["merge_read_timeout_seconds"],
                read_pr_state,
            ),
            python=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHON", sys.executable),
            extra_pythonpath=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHONPATH"),
        ),
        integration_rows=read_rows,
        integration_max_age_s=_integration_max_age(
            contract["sprint_closer"]["integration_freshness"], settings_store
        ),
        pr_state=read_pr_state,
        overlay=overlay,
    )
