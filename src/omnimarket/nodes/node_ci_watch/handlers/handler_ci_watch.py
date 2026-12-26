# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCiWatch — CI status read and failure classification.

Handler for classifying CI terminal state. It sends no repair: when
``auto_fix=True`` and checks are failing, the run ends at once as ``failed``
with the failed checks and an ``auto_fix_status`` that starts
``repair_not_sent``, so the caller can hand the repair to someone.

When dry_run=True, returns a synthetic passed result without any subprocess
calls. This is the path exercised by golden chain tests.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[4]


class EnumCiTerminalStatus(StrEnum):
    """Terminal CI status."""

    PASSED = "passed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    ERROR = "error"
    # Auto-fix terminal statuses
    FIXED = "fixed"
    UNFIXABLE = "unfixable"
    # Event-delivery-gap terminal status (OMN-13416): a required workflow never
    # fired on HEAD, leaving the PR BLOCKED with no failure; a safe empty-commit
    # re-trigger was performed to re-deliver the missing workflow events.
    RETRIGGERED = "retriggered"


class ModelCiWatchCommand(BaseModel):
    """Input command for CI watch handler."""

    model_config = ConfigDict(extra="forbid")

    pr_number: int
    repo: str
    correlation_id: str
    timeout_minutes: int = 60
    auto_fix: bool = False
    max_fix_cycles: int = 3
    dry_run: bool = False
    # OMN-13416 — CI event-delivery-gap detection + safe re-trigger.
    # When a BLOCKED PR has no failing checks but one or more *required*
    # workflow contexts produced ZERO runs on HEAD (GitHub dropped the
    # workflow-dispatch event), perform ONE safe empty-commit re-trigger.
    auto_retrigger: bool = False
    max_retriggers: int = 1
    base_branch: str = "dev"


class ModelFailedCheck(BaseModel):
    """A single failed CI check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    conclusion: str
    url: str = ""


class ModelCiStatusFetch(BaseModel):
    """Outcome of a single CI-status fetch via the gh CLI.

    Distinguishes three states that ``(list, str)`` tuples conflated:

    * green     — ``failed_checks == []`` and ``query_error is None``
    * failing   — ``failed_checks`` non-empty, ``query_error is None``
    * query err — ``query_error`` set (gh CLI/transport/parse failure)

    The query-error state MUST NOT be read as green. Collapsing a gh query
    error into an empty ``failed_checks`` list is the OMN-12428 false-positive:
    a CI watcher that reports PASSED on its own query error would green-light a
    PR whose CI is actually red or unknown.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    failed_checks: list[ModelFailedCheck] = Field(default_factory=list)
    failure_summary: str = ""
    query_error: str | None = None


class ModelEventDeliveryGap(BaseModel):
    """Outcome of the CI event-delivery-gap probe (OMN-13416).

    A *gap* is a required workflow context that produced ZERO runs on HEAD —
    it never appears in the PR's ``statusCheckRollup`` while the PR sits
    ``mergeStateStatus=BLOCKED``. This is pure GitHub event-delivery flakiness:
    the workflow-dispatch event was dropped, so the required check has nothing
    to re-run and the PR is wedged with no failure to fix.

    ``detected`` is True ONLY when the PR is BLOCKED, the required-context set is
    known (non-empty), and at least one required context is missing from the
    reported rollup. A genuinely-pending check (present but not COMPLETED) and a
    genuinely-failing check (present, FAILURE) are NOT gaps — they have runs.

    Fail-soft: if branch protection can't be read the required set is empty and
    ``detected`` is False. We never fabricate a gap from a failed query, because
    a fabricated gap would trigger a blind empty-commit push.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    detected: bool = False
    missing_required_contexts: list[str] = Field(default_factory=list)
    head_sha: str = ""
    merge_state_status: str = ""
    reason: str = ""


class ModelCiFixCycle(BaseModel):
    """Record for a single auto-fix cycle attempt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cycle_number: int
    failed_checks_before: list[ModelFailedCheck]
    failure_summary_before: str
    dispatch_worker_name: str = ""
    dispatch_status: str = ""
    failed_checks_after: list[ModelFailedCheck] = Field(default_factory=list)
    ci_green_after: bool = False
    error: str = ""


class ModelCiWatchResult(BaseModel):
    """Result emitted by HandlerCiWatch."""

    model_config = ConfigDict(extra="forbid")

    correlation_id: str
    pr_number: int
    repo: str
    terminal_status: EnumCiTerminalStatus
    failed_checks: list[ModelFailedCheck] = Field(default_factory=list)
    failure_summary: str = ""
    auto_fix_status: str = ""
    cycles: list[ModelCiFixCycle] = Field(default_factory=list)
    dry_run: bool = False
    started_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    completed_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


class HandlerCiWatch:
    """CI status handler.

    Wraps ``gh pr view`` and ``gh run view --log-failed`` to classify
    terminal CI state. It sends no repair: ``auto_fix=True`` with failed
    checks ends ``failed`` with a ``repair_not_sent`` status.

    dry_run=True returns a synthetic passed result for golden chain tests.
    """

    # A check's state is its conclusion once a run is COMPLETED (its status
    # until then), or the state of a commit status. These are the failing ones.
    FAILED_STATES = frozenset(
        {
            "ACTION_REQUIRED",
            "CANCELLED",
            "ERROR",
            "FAILURE",
            "STARTUP_FAILURE",
            "TIMED_OUT",
        }
    )

    def handle(self, command: ModelCiWatchCommand) -> ModelCiWatchResult:
        """Primary handler protocol entry point."""
        started_at = datetime.now(tz=UTC)

        if command.dry_run:
            return ModelCiWatchResult(
                correlation_id=command.correlation_id,
                pr_number=command.pr_number,
                repo=command.repo,
                terminal_status=EnumCiTerminalStatus.PASSED,
                failed_checks=[],
                failure_summary="",
                dry_run=True,
                started_at=started_at,
                completed_at=datetime.now(tz=UTC),
            )

        fetch = self._fetch_ci_status(command.repo, command.pr_number)

        # FAIL LOUD: a gh query/transport/parse error is an UNKNOWN CI state,
        # never a green PASS (OMN-12428). Coercing it into PASSED would
        # green-light a PR whose CI is actually red or unknown.
        if fetch.query_error is not None:
            return self._error_result(
                command=command,
                failure_summary=fetch.failure_summary,
                started_at=started_at,
            )

        if not fetch.failed_checks:
            # No failing checks. But "no failing checks" is NOT "mergeable": a
            # PR can sit BLOCKED because a *required* workflow never fired on
            # HEAD (GitHub dropped the workflow-dispatch event). Probe for that
            # event-delivery gap and, if found, perform ONE safe re-trigger
            # rather than reporting a misleading PASSED on a wedged PR
            # (OMN-13416).
            if command.auto_retrigger and command.max_retriggers > 0:
                retrigger_result = self._handle_event_delivery_gap(
                    command=command, started_at=started_at
                )
                if retrigger_result is not None:
                    return retrigger_result

            return ModelCiWatchResult(
                correlation_id=command.correlation_id,
                pr_number=command.pr_number,
                repo=command.repo,
                terminal_status=EnumCiTerminalStatus.PASSED,
                failed_checks=[],
                failure_summary="",
                dry_run=False,
                started_at=started_at,
                completed_at=datetime.now(tz=UTC),
            )

        # Failures detected
        if not command.auto_fix:
            return ModelCiWatchResult(
                correlation_id=command.correlation_id,
                pr_number=command.pr_number,
                repo=command.repo,
                terminal_status=EnumCiTerminalStatus.FAILED,
                failed_checks=fetch.failed_checks,
                failure_summary=fetch.failure_summary,
                dry_run=False,
                started_at=started_at,
                completed_at=datetime.now(tz=UTC),
            )

        # A fix was asked for and none can be sent: say so, do not wait.
        return ModelCiWatchResult(
            correlation_id=command.correlation_id,
            pr_number=command.pr_number,
            repo=command.repo,
            terminal_status=EnumCiTerminalStatus.FAILED,
            failed_checks=fetch.failed_checks,
            failure_summary=fetch.failure_summary,
            auto_fix_status="repair_not_sent: no repair was sent",
            dry_run=False,
            started_at=started_at,
            completed_at=datetime.now(tz=UTC),
        )

    def _error_result(
        self,
        *,
        command: ModelCiWatchCommand,
        failure_summary: str,
        started_at: datetime,
    ) -> ModelCiWatchResult:
        """Build an ERROR terminal result for an UNKNOWN CI state.

        Emitted when the gh query itself errors (CLI error, transport failure,
        or unparseable output). This is the fail-loud path that replaces the
        OMN-12428 false-positive where a query error was coerced into PASSED.
        """
        logger.error(
            "ci_watch query error for %s#%d — reporting ERROR (not passed): %s",
            command.repo,
            command.pr_number,
            failure_summary[:200],
        )
        return ModelCiWatchResult(
            correlation_id=command.correlation_id,
            pr_number=command.pr_number,
            repo=command.repo,
            terminal_status=EnumCiTerminalStatus.ERROR,
            failed_checks=[],
            failure_summary=failure_summary,
            dry_run=False,
            started_at=started_at,
            completed_at=datetime.now(tz=UTC),
        )

    # ------------------------------------------------------------------
    # OMN-13416 — CI event-delivery-gap detection + safe re-trigger
    # ------------------------------------------------------------------

    def _handle_event_delivery_gap(
        self,
        *,
        command: ModelCiWatchCommand,
        started_at: datetime,
    ) -> ModelCiWatchResult | None:
        """Probe for an event-delivery gap and safely re-trigger if found.

        Returns a RETRIGGERED result when a gap is detected and the re-trigger
        succeeds. Returns ``None`` (let the caller fall through to PASSED) when
        there is no gap, when the re-trigger is capped out, or when the
        re-trigger itself fails (we never silently swallow a wedged PR — the
        next sweep tick re-probes).
        """
        gap = self._probe_event_delivery_gap(
            repo=command.repo,
            pr_number=command.pr_number,
            base_branch=command.base_branch,
        )
        if not gap.detected:
            return None

        logger.warning(
            "ci_watch event-delivery gap on %s#%d: %s never fired on HEAD %s — "
            "performing safe re-trigger",
            command.repo,
            command.pr_number,
            ", ".join(gap.missing_required_contexts),
            gap.head_sha[:12],
        )

        retrigger_count = self._record_retrigger_attempt(
            repo=command.repo,
            pr_number=command.pr_number,
            head_sha=gap.head_sha,
        )
        if retrigger_count > command.max_retriggers:
            return self._error_result(
                command=command,
                failure_summary=(
                    f"CI event-delivery gap persists for HEAD {gap.head_sha[:12]}, "
                    f"but max_retriggers={command.max_retriggers} is exhausted."
                ),
                started_at=started_at,
            )

        ok, error = self._retrigger_via_empty_commit(
            repo=command.repo,
            pr_number=command.pr_number,
            head_sha=gap.head_sha,
        )

        summary = (
            f"CI event-delivery gap: required workflow(s) "
            f"[{', '.join(gap.missing_required_contexts)}] produced 0 runs on "
            f"HEAD {gap.head_sha[:12]} while PR is "
            f"{gap.merge_state_status}. "
            + (
                "Re-triggered via empty commit."
                if ok
                else f"Re-trigger FAILED: {error}"
            )
        )

        if not ok:
            # Re-trigger failed — surface as ERROR (UNKNOWN), never a green PASS
            # on a wedged PR. The sweep loop will re-probe on the next tick.
            return self._error_result(
                command=command,
                failure_summary=summary,
                started_at=started_at,
            )

        return ModelCiWatchResult(
            correlation_id=command.correlation_id,
            pr_number=command.pr_number,
            repo=command.repo,
            terminal_status=EnumCiTerminalStatus.RETRIGGERED,
            failed_checks=[],
            failure_summary=summary,
            auto_fix_status="event_delivery_gap_retriggered",
            dry_run=False,
            started_at=started_at,
            completed_at=datetime.now(tz=UTC),
        )

    def _probe_event_delivery_gap(
        self,
        *,
        repo: str,
        pr_number: int,
        base_branch: str,
    ) -> ModelEventDeliveryGap:
        """Fetch live PR + branch-protection state and classify any gap.

        Fail-soft: any gh query error yields ``detected=False`` (empty required
        set), so a transport failure can never trigger a blind re-trigger.
        """
        required_contexts = self._fetch_required_contexts(repo, base_branch)
        merge_state_status, head_sha, reported_contexts = self._fetch_pr_rollup(
            repo, pr_number
        )
        return self._detect_event_delivery_gap(
            required_contexts=required_contexts,
            reported_contexts=reported_contexts,
            merge_state_status=merge_state_status,
            head_sha=head_sha,
        )

    def _detect_event_delivery_gap(
        self,
        *,
        required_contexts: list[str],
        reported_contexts: set[str],
        merge_state_status: str,
        head_sha: str,
    ) -> ModelEventDeliveryGap:
        """Pure classification: required contexts absent from the rollup = gap.

        A gap is only claimed when the PR is BLOCKED and the required set is
        known (non-empty). Required contexts not present in ``reported_contexts``
        produced zero runs on HEAD (the workflow-dispatch event was dropped).
        """
        if merge_state_status != "BLOCKED" or not required_contexts:
            return ModelEventDeliveryGap(
                detected=False,
                missing_required_contexts=[],
                head_sha=head_sha,
                merge_state_status=merge_state_status,
                reason="not blocked or required set unknown",
            )

        missing = [c for c in required_contexts if c not in reported_contexts]
        if not missing:
            return ModelEventDeliveryGap(
                detected=False,
                missing_required_contexts=[],
                head_sha=head_sha,
                merge_state_status=merge_state_status,
                reason="all required contexts reported",
            )

        return ModelEventDeliveryGap(
            detected=True,
            missing_required_contexts=missing,
            head_sha=head_sha,
            merge_state_status=merge_state_status,
            reason=(f"{len(missing)} required workflow(s) produced 0 runs on HEAD"),
        )

    def _fetch_required_contexts(self, repo: str, base_branch: str) -> list[str]:
        """Fetch the required status-check contexts for the base branch.

        Fail-soft: returns ``[]`` on any gh error (the gap probe then claims no
        gap). Branch-protection reads can 404 for forks / insufficient scope —
        that must not fabricate a gap.
        """
        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{repo}/branches/{base_branch}/protection/required_status_checks",
                "--jq",
                ".contexts",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            logger.info(
                "ci_watch could not read required contexts for %s@%s: %s",
                repo,
                base_branch,
                result.stderr.strip()[:160],
            )
            return []
        try:
            contexts = json.loads(result.stdout)
        except json.JSONDecodeError:
            return []
        if not isinstance(contexts, list):
            return []
        return [str(c) for c in contexts]

    def _fetch_pr_rollup(self, repo: str, pr_number: int) -> tuple[str, str, set[str]]:
        """Return (merge_state_status, head_sha, reported_context_names).

        Fail-soft: returns ``("", "", set())`` on any gh error so the detector
        treats state as unknown (no gap).
        """
        result = subprocess.run(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                repo,
                "--json",
                "mergeStateStatus,headRefOid,statusCheckRollup",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            logger.info(
                "ci_watch could not read PR rollup for %s#%d: %s",
                repo,
                pr_number,
                result.stderr.strip()[:160],
            )
            return "", "", set()
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            return "", "", set()

        merge_state = str(data.get("mergeStateStatus") or "")
        head_sha = str(data.get("headRefOid") or "")
        rollup = data.get("statusCheckRollup") or []
        reported = {
            str(entry.get("name"))
            for entry in rollup
            if isinstance(entry, dict) and entry.get("name")
        }
        return merge_state, head_sha, reported

    def _retrigger_via_empty_commit(
        self, *, repo: str, pr_number: int, head_sha: str
    ) -> tuple[bool, str]:
        """Safely re-trigger CI on a wedged PR via an empty commit.

        Uses ``gh pr checkout`` into a throwaway temp clone, makes an empty
        ``--allow-empty`` commit, and pushes the PR's head branch. This re-fires
        the dropped workflow-dispatch events without changing any file content.
        Returns ``(ok, error_message)``.
        """
        import tempfile

        # Resolve the PR's head branch so we push to the right ref.
        branch_result = subprocess.run(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                repo,
                "--json",
                "headRefName,headRefOid",
                "--jq",
                "{headRefName, headRefOid}",
            ],
            capture_output=True,
            text=True,
        )
        if branch_result.returncode != 0:
            return False, (
                f"could not resolve head branch: {branch_result.stderr.strip()[:160]}"
            )
        try:
            branch_data = json.loads(branch_result.stdout)
        except json.JSONDecodeError:
            return False, "could not parse head branch response"
        if not isinstance(branch_data, dict):
            return False, "invalid head branch response"
        head_branch = str(branch_data.get("headRefName") or "")
        current_head_sha = str(branch_data.get("headRefOid") or "")
        if not head_branch:
            return False, "empty head branch name"
        if current_head_sha != head_sha:
            return (
                False,
                f"head branch moved: expected {head_sha}, got {current_head_sha}",
            )

        with tempfile.TemporaryDirectory(prefix="ci-watch-retrigger-") as tmp:
            clone_dir = Path(tmp) / "repo"
            clone = subprocess.run(
                [
                    "gh",
                    "repo",
                    "clone",
                    repo,
                    str(clone_dir),
                    "--",
                    "--depth",
                    "1",
                    "--branch",
                    head_branch,
                ],
                capture_output=True,
                text=True,
            )
            if clone.returncode != 0:
                return False, f"clone failed: {clone.stderr.strip()[:160]}"

            rev_parse = subprocess.run(
                ["git", "-C", str(clone_dir), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
            )
            if rev_parse.returncode != 0:
                return False, (
                    f"head verification failed: {rev_parse.stderr.strip()[:160]}"
                )
            cloned_head_sha = rev_parse.stdout.strip()
            if cloned_head_sha != head_sha:
                return (
                    False,
                    f"cloned head moved: expected {head_sha}, got {cloned_head_sha}",
                )

            commit = subprocess.run(
                [
                    "git",
                    "-C",
                    str(clone_dir),
                    "-c",
                    "user.name=omnimarket-ci",
                    "-c",
                    "user.email=omnimarket-ci@users.noreply.github.com",
                    "commit",
                    "--allow-empty",
                    "-m",
                    f"ci: re-trigger dropped required workflows on #{pr_number}",
                ],
                capture_output=True,
                text=True,
            )
            if commit.returncode != 0:
                return False, f"empty commit failed: {commit.stderr.strip()[:160]}"

            push = subprocess.run(
                ["git", "-C", str(clone_dir), "push", "origin", head_branch],
                capture_output=True,
                text=True,
            )
            if push.returncode != 0:
                return False, f"push failed: {push.stderr.strip()[:160]}"

        logger.info(
            "ci_watch re-triggered CI on %s#%d via empty commit on %s",
            repo,
            pr_number,
            head_branch,
        )
        return True, ""

    def _record_retrigger_attempt(
        self, *, repo: str, pr_number: int, head_sha: str
    ) -> int:
        """Persist a re-trigger count keyed by repo, PR, and exact HEAD SHA."""
        marker_dir = (
            _resolve_state_dir()
            / "ci-watch"
            / "event-delivery-gap-retriggers"
            / _safe_segment(repo)
            / str(pr_number)
        )
        marker_dir.mkdir(parents=True, exist_ok=True)
        marker_path = marker_dir / f"{head_sha}.json"
        count = 0
        if marker_path.exists():
            try:
                data = json.loads(marker_path.read_text(encoding="utf-8"))
                count = int(data.get("count") or 0) if isinstance(data, dict) else 0
            except (OSError, ValueError, json.JSONDecodeError):
                count = 0
        count += 1
        marker_path.write_text(
            json.dumps(
                {
                    "repo": repo,
                    "pr_number": pr_number,
                    "head_sha": head_sha,
                    "count": count,
                    "updated_at": datetime.now(tz=UTC).isoformat(),
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        return count

    def _fetch_ci_status(self, repo: str, pr_number: int) -> ModelCiStatusFetch:
        """Fetch CI check status via gh CLI.

        Reads ``gh pr view --json statusCheckRollup``. ``gh pr checks --json``
        is not used: the gh packaged by the runtime image's distribution
        rejects that flag, so no deployed run could read a check (OMN-28358).

        Returns a ``ModelCiStatusFetch``. A gh CLI / transport / parse failure,
        or a head with no checks, sets ``query_error`` (non-None) — the caller
        MUST treat that as an UNKNOWN/ERROR terminal state, never as a green
        PASS. An empty ``failed_checks`` with ``query_error is None`` is the
        only true green.
        """
        result = subprocess.run(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                repo,
                "--json",
                "statusCheckRollup",
            ],
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            return self._query_error(repo, pr_number, result.stderr.strip()[:200])

        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            return self._query_error(repo, pr_number, f"JSON parse error: {exc}")

        rollup = data.get("statusCheckRollup") if isinstance(data, dict) else None
        if not isinstance(rollup, list) or not all(
            isinstance(entry, dict) for entry in rollup
        ):
            return self._query_error(repo, pr_number, "no check rollup in the reply")
        if not rollup:
            return self._query_error(repo, pr_number, "no checks reported on head")

        failed: list[ModelFailedCheck] = []
        for check in _latest_checks(rollup):
            if check.get("status") not in (None, "COMPLETED"):
                continue
            state = str(check.get("conclusion") or check.get("state") or "").upper()
            if state in self.FAILED_STATES:
                failed.append(
                    ModelFailedCheck(
                        name=str(
                            check.get("name") or check.get("context") or "unknown"
                        ),
                        conclusion=state.lower(),
                        url=str(
                            check.get("detailsUrl") or check.get("targetUrl") or ""
                        ),
                    )
                )

        failure_summary = ""
        if failed:
            failure_summary = self._fetch_failure_log(repo, pr_number)

        return ModelCiStatusFetch(
            failed_checks=failed,
            failure_summary=failure_summary,
            query_error=None,
        )

    def _query_error(
        self, repo: str, pr_number: int, detail: str
    ) -> ModelCiStatusFetch:
        """An unreadable check state, which is never green."""
        error_text = f"gh pr view error: {detail}"
        logger.warning("gh check read failed for %s#%d: %s", repo, pr_number, detail)
        return ModelCiStatusFetch(
            failed_checks=[],
            failure_summary=error_text,
            query_error=error_text,
        )

    def _fetch_failure_log(self, repo: str, pr_number: int) -> str:
        """Fetch truncated failure log via gh run view --log-failed."""
        # Get most recent failed run ID
        run_result = subprocess.run(
            [
                "gh",
                "run",
                "list",
                "--repo",
                repo,
                "--json",
                "databaseId,status,conclusion",
                "--limit",
                "5",
            ],
            capture_output=True,
            text=True,
        )

        if run_result.returncode != 0:
            return f"Could not fetch run list: {run_result.stderr.strip()[:200]}"

        try:
            runs = json.loads(run_result.stdout)
        except json.JSONDecodeError:
            return "Could not parse run list"

        failed_run_id = None
        for run in runs:
            if run.get("conclusion") in ("failure", "timed_out"):
                failed_run_id = run.get("databaseId")
                break

        if not failed_run_id:
            return "No failed run found"

        log_result = subprocess.run(
            [
                "gh",
                "run",
                "view",
                str(failed_run_id),
                "--repo",
                repo,
                "--log-failed",
            ],
            capture_output=True,
            text=True,
        )

        if log_result.returncode != 0:
            return f"Log fetch error: {log_result.stderr.strip()[:200]}"

        # Truncate to 2000 chars to keep event payload small
        return log_result.stdout[:2000]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _latest_checks(rollup: list[dict[str, object]]) -> list[dict[str, object]]:
    """Keep the latest run of each check, as ``gh pr checks`` does.

    The rollup also carries the runs a rerun or a concurrency cancel replaced.
    A check is a commit status context, or a job name within one workflow.
    """
    latest: dict[tuple[str, str], dict[str, object]] = {}
    for check in rollup:
        key = (
            str(check.get("workflowName") or ""),
            str(check.get("name") or check.get("context") or ""),
        )
        seen = latest.get(key)
        if seen is None or str(check.get("startedAt") or "") >= str(
            seen.get("startedAt") or ""
        ):
            latest[key] = check
    return list(latest.values())


def _safe_segment(value: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-")


def _resolve_state_dir() -> Path:
    raw = os.environ.get("ONEX_STATE_DIR")
    if raw:
        return Path(raw)
    omni_home = os.environ.get("OMNI_HOME")
    if omni_home:
        return Path(omni_home) / ".onex_state"
    return _REPO_ROOT.parent / ".onex_state"


__all__: list[str] = [
    "EnumCiTerminalStatus",
    "HandlerCiWatch",
    "ModelCiFixCycle",
    "ModelCiStatusFetch",
    "ModelCiWatchCommand",
    "ModelCiWatchResult",
    "ModelEventDeliveryGap",
    "ModelFailedCheck",
]
