# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPrLifecycleMerge — auto-merge execution for green PRs.

Consumes triage events for PRs classified green and calls the GitHub merge
API via a protocol-injected adapter. Respects per-repo merge queue policy:
  - use_merge_queue=True  -> --auto (no method; queue determines strategy)
  - use_merge_queue=False -> --squash --auto

Protocol-injected ProtocolGitHubMergeAdapter allows mock substitution in
tests with zero infrastructure.

A PR that carries a hold marker (OMN-15483) is INELIGIBLE to land regardless of
how green its required checks are. The marker vocabulary is the one that already
shipped for companion authoring (OMN-14741 F-17), hoisted to
``omnimarket.merge_control.hold_marker`` so exactly one definition exists.

Related:
    - OMN-8084: Create pr_lifecycle_merge_effect Node
    - OMN-15483: honor the do-not-merge / verification-hold vocabulary here, so
      the sweep cannot land a PR inside an open adversarial-verification window
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from omnimarket.merge_control.hold_marker import evaluate_merge_hold
from omnimarket.models.model_pr_sweep_conclusion import EnumPrMergeAction
from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_command import (
    ModelPrMergeCommand,
)
from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_receipt import (
    ModelPrMergeReceipt,
)
from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_result import (
    ModelPrMergeResult,
)

logger = logging.getLogger(__name__)

HandlerType = Literal["NODE_HANDLER", "INFRA_HANDLER", "PROJECTION_HANDLER"]
HandlerCategory = Literal["EFFECT", "COMPUTE", "NONDETERMINISTIC_COMPUTE"]

_EXPECTED_VERDICT = "green"
_QUEUE_ACTIONS = (EnumPrMergeAction.ENQUEUED, EnumPrMergeAction.ALREADY_QUEUED)


# ---------------------------------------------------------------------------
# Adapter protocol — injected at construction; swapped for mocks in tests
# ---------------------------------------------------------------------------


@runtime_checkable
class ProtocolGitHubMergeAdapter(Protocol):
    """Minimal GitHub merge operations required by the merge effect.

    Implementations call the GitHub API to trigger auto-merge.
    The merge strategy is determined by ``use_merge_queue``:
      - True  -> merge queue path (--auto, no method)
      - False -> squash auto-merge (--squash --auto)
    """

    async def merge_pr(
        self,
        repo: str,
        pr_number: int,
        use_merge_queue: bool,
    ) -> ModelPrMergeReceipt:
        """Execute auto-merge for a PR.

        Args:
            repo: GitHub repo slug (owner/repo).
            pr_number: PR number to merge.
            use_merge_queue: When True, use merge queue path; else squash.

        Returns:
            The node id, what was done and a human-readable text.
        """
        ...

    async def post_pr_comment(
        self,
        repo: str,
        pr_number: int,
        body: str,
    ) -> None:
        """Post a comment on a PR.

        Args:
            repo: GitHub repo slug (owner/repo).
            pr_number: PR number to comment on.
            body: Comment body text.
        """
        ...


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class HandlerPrLifecycleMerge:
    """Executes auto-merge for PRs classified green by triage.

    Accepts a protocol adapter for GitHub merge operations so tests can
    inject mocks without any infrastructure. Non-dry-run execution requires an
    adapter; dry-run behavior is handled internally without external calls.

    Merge queue policy:
      - use_merge_queue=True  -> merge queue path (no method specified)
      - use_merge_queue=False -> squash auto-merge
    """

    def __init__(
        self,
        github_adapter: ProtocolGitHubMergeAdapter | None = None,
    ) -> None:
        self._github = github_adapter

    @property
    def handler_type(self) -> HandlerType:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> HandlerCategory:
        return "EFFECT"

    @property
    def correlation_id(self) -> UUID | None:
        return None

    async def handle(self, command: ModelPrMergeCommand) -> ModelPrMergeResult:
        """Execute auto-merge for a green PR.

        Validates that the triage verdict is 'green' before proceeding.
        In dry_run mode, the handler describes the action that would be taken
        without making any external calls.

        Args:
            command: Merge command including PR coordinates and policy flags.

        Returns:
            ModelPrMergeResult with the typed action and its description.
        """
        logger.info(
            "PR lifecycle merge: pr=%s repo=%s verdict=%s use_merge_queue=%s "
            "dry_run=%s correlation_id=%s",
            command.pr_number,
            command.repo,
            command.triage_verdict,
            command.use_merge_queue,
            command.dry_run,
            command.correlation_id,
        )

        if command.triage_verdict != _EXPECTED_VERDICT:
            msg = (
                f"Merge effect received non-green triage verdict "
                f"'{command.triage_verdict}' for {command.repo}#{command.pr_number}. "
                f"Only 'green' PRs should be sent to this node."
            )
            logger.warning(msg)
            return ModelPrMergeResult(
                correlation_id=command.correlation_id,
                pr_number=command.pr_number,
                repo=command.repo,
                action=EnumPrMergeAction.FAILED,
                merge_action=f"skipped: verdict={command.triage_verdict!r} is not green",
                error=msg,
                completed_at=datetime.now(tz=UTC),
            )

        # OMN-15483: the hold gate. A PR explicitly marked do-not-merge /
        # verification-hold does not land, no matter how green it is, and an
        # UNREADABLE hold state refuses too (never decays to "clear"). This runs
        # before the dry-run branch on purpose: a dry run must report the hold it
        # would have honored, not a merge it would never have performed.
        hold = evaluate_merge_hold(
            title=command.pr_title,
            labels=command.pr_labels,
        )
        if not hold.is_merge_eligible:
            logger.warning(
                "PR lifecycle merge REFUSED (hold): pr=%s repo=%s status=%s "
                "token=%r source=%s unobserved=%s correlation_id=%s",
                command.pr_number,
                command.repo,
                hold.status.value,
                hold.matched_token,
                hold.matched_source,
                ",".join(hold.unobserved_sources) or "-",
                command.correlation_id,
            )
            return ModelPrMergeResult(
                correlation_id=command.correlation_id,
                pr_number=command.pr_number,
                repo=command.repo,
                action=EnumPrMergeAction.HELD,
                # Names the matched token so a sweep receipt shows WHY this PR
                # was skipped, not merely that it was (criterion 5).
                merge_action=f"skipped: merge hold ({hold.status.value}) — {hold.reason}",
                # Deliberately NOT an error: a hold is a correct, expected
                # no-op, not a failure.
                error=None,
                hold_status=hold.status.value,
                hold_matched_token=hold.matched_token,
                hold_matched_source=hold.matched_source,
                hold_unobserved_sources=hold.unobserved_sources,
                completed_at=datetime.now(tz=UTC),
            )

        merge_action: str
        error: str | None = None
        action = EnumPrMergeAction.FAILED
        node_id: str | None = None

        if command.dry_run:
            strategy = "queue" if command.use_merge_queue else "squash"
            merge_action = f"[noop] would auto-merge {command.repo}#{command.pr_number} via {strategy}"
            return ModelPrMergeResult(
                correlation_id=command.correlation_id,
                pr_number=command.pr_number,
                repo=command.repo,
                action=EnumPrMergeAction.PREVIEW,
                merge_action=merge_action,
                error=error,
                hold_status=hold.status.value,
                hold_unobserved_sources=hold.unobserved_sources,
                completed_at=datetime.now(tz=UTC),
            )

        if self._github is None:
            error = (
                "Non-dry-run PR lifecycle merge requires an injected GitHub "
                "merge adapter; refusing to use a no-op fallback."
            )
            logger.error(
                "PR lifecycle merge misconfigured: pr=%s repo=%s correlation_id=%s",
                command.pr_number,
                command.repo,
                command.correlation_id,
            )
            return ModelPrMergeResult(
                correlation_id=command.correlation_id,
                pr_number=command.pr_number,
                repo=command.repo,
                action=EnumPrMergeAction.FAILED,
                merge_action="failed: missing GitHub merge adapter",
                error=error,
                hold_status=hold.status.value,
                hold_unobserved_sources=hold.unobserved_sources,
                completed_at=datetime.now(tz=UTC),
            )

        try:
            receipt = await self._github.merge_pr(
                repo=command.repo,
                pr_number=command.pr_number,
                use_merge_queue=command.use_merge_queue,
            )
            action, node_id = receipt.action, receipt.node_id
            merge_action = receipt.detail
            # Said before anything is confirmed: only what is known now.
            said = (
                "placed in the merge queue"
                if action in _QUEUE_ACTIONS
                else "merge requested"
            )
            comment_body = (
                f"<!-- onex-correlation-id: {command.correlation_id} -->\n"
                f"Merge-sweep: {said} | correlation_id: `{command.correlation_id}`"
            )
            try:
                await self._github.post_pr_comment(
                    repo=command.repo,
                    pr_number=command.pr_number,
                    body=comment_body,
                )
            except Exception as comment_exc:
                logger.warning(
                    "PR lifecycle merge: failed to post correlation comment pr=%s repo=%s correlation_id=%s: %s",
                    command.pr_number,
                    command.repo,
                    command.correlation_id,
                    comment_exc,
                )
        except Exception as exc:
            merge_action = f"failed: {exc}"
            error = str(exc)
            logger.warning(
                "PR lifecycle merge failed: pr=%s repo=%s error=%s",
                command.pr_number,
                command.repo,
                exc,
                exc_info=True,
            )

        logger.info(
            "PR lifecycle merge complete: pr=%s repo=%s action=%s",
            command.pr_number,
            command.repo,
            action.value,
        )

        return ModelPrMergeResult(
            correlation_id=command.correlation_id,
            pr_number=command.pr_number,
            repo=command.repo,
            action=action,
            node_id=node_id,
            merge_action=merge_action,
            error=error,
            hold_status=hold.status.value,
            hold_unobserved_sources=hold.unobserved_sources,
            completed_at=datetime.now(tz=UTC),
        )


__all__: list[str] = [
    "HandlerPrLifecycleMerge",
    "ProtocolGitHubMergeAdapter",
]
