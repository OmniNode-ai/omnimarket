# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing decision's merged-tree gate, asked before a hand merge; no merge is sent (OMN-28857)."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import click
from pydantic import ValidationError

from omnimarket.nodes.node_hand_merge_gate_effect.models.model_hand_merge_gate import (
    ModelHandMergeGateRequest,
    ModelHandMergeGateResult,
)
from omnimarket.nodes.node_pr_landing_decision_compute.adapters.merged_tree_check import (
    build_clone_merged_tree_reader,
)
from omnimarket.nodes.node_pr_landing_decision_compute.merged_tree_gate import (
    SKIP_FOR_MERGED_TREE,
    EnumMergedTreeVerdict,
    read_merged_tree_gate,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingCi,
    EnumLandingPrState,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingPolicy,
    ModelLandingPrFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_merged_tree import (
    ModelLandingMergedTreeCheck,
)

#: The verbs that ask the gate; every other unserved verb is refused without a reading.
_GATED_VERBS = frozenset({"merge", "pr-merge", "enqueue"})
_EXIT_GATE_NO = 1
_EXIT_NOT_SERVED = 2
_TARGET = re.compile(r"^([^/#]+/[^/#]+)#(\d+)$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
#: ``created_at`` is required by the facts model and the merged-tree gate does not read it.
_UNREAD_CREATED_AT = datetime(1970, 1, 1, tzinfo=UTC)

WatcherHead = Callable[[str, int | None, str | None], str]
ClonePath = Callable[[str], Path | None]


class HandlerHandMergeGate:
    """Answers the merged-tree gate for one hand merge, and is the ``onex scm`` verb that asks it."""

    def handle(self, request: ModelHandMergeGateRequest) -> ModelHandMergeGateResult:
        """The gate's reading of the clone; a head or clone that cannot be read is a no."""
        pr = f"{request.repo}#{request.number}"
        head = request.head_sha or ""
        fact = None
        if request.clone_path is not None and _SHA.match(head):
            clone_root = Path(request.clone_path).parent
            fact = build_clone_merged_tree_reader(clone_root)(pr, head)
        if fact is None:
            return ModelHandMergeGateResult(
                pr=pr,
                head_sha=head,
                gate_passes=False,
                reason=SKIP_FOR_MERGED_TREE[EnumMergedTreeVerdict.UNREAD].value,
                detail="no merged-tree fact was read for the PR",
            )
        if request.check_path is not None:
            check = ModelLandingMergedTreeCheck.model_validate_json(
                Path(request.check_path).read_text(encoding="utf-8")
            )
            fact = fact.model_copy(update={"check": check})
        facts = ModelLandingPrFacts(
            pr=pr,
            head_sha=head,
            state=EnumLandingPrState.OPEN,
            ci=EnumLandingCi.GREEN,
            created_at=_UNREAD_CREATED_AT,
            merged_tree=fact,
        )
        reading = read_merged_tree_gate(
            facts, ModelLandingPolicy(merged_tree_read_expected=True)
        )
        if reading is None:
            return ModelHandMergeGateResult(
                pr=pr,
                head_sha=head,
                gate_passes=True,
                reason="no_shared_area",
                detail="nothing merged since the merge-base shares an area",
                base_head=fact.base_head,
            )
        passes = reading.verdict is EnumMergedTreeVerdict.PASS
        return ModelHandMergeGateResult(
            pr=pr,
            head_sha=head,
            gate_passes=passes,
            reason="merged_tree_pass"
            if passes
            else SKIP_FOR_MERGED_TREE[reading.verdict].value,
            detail=reading.detail,
            shared=reading.shared,
            tests_required=reading.tests_required,
            base_head=fact.base_head,
        )

    def command(
        self,
        verb: str,
        handled_by: str,
        watcher_head: WatcherHead,
        clone_path: ClonePath,
    ) -> click.Command:
        """The click command of one unserved ``onex scm`` verb."""
        refusal = (
            f"onex scm {verb}: no source-control node operation serves this verb. "
            f"It is done by {handled_by}."
        )

        def run(
            target: str | None,
            head_sha: str | None,
            watcher_state: str | None,
            merged_tree_check: str | None,
        ) -> None:
            match = _TARGET.match(target or "")
            if verb not in _GATED_VERBS or match is None:
                click.echo(refusal, err=True)
                sys.exit(_EXIT_NOT_SERVED)
            repo, number = match.group(1), int(match.group(2))
            head = head_sha
            if head is None:
                try:
                    head = watcher_head(repo, number, watcher_state)
                except click.UsageError as exc:
                    click.echo(exc.message, err=True)
            clone = clone_path(repo)
            try:
                result = self.handle(
                    ModelHandMergeGateRequest(
                        repo=repo,
                        number=number,
                        head_sha=head,
                        clone_path=str(clone) if clone else None,
                        check_path=merged_tree_check,
                    )
                )
            except (OSError, ValidationError) as exc:
                raise click.UsageError(f"unreadable merged-tree check: {exc}") from exc
            click.echo(result.model_dump_json())
            if not result.gate_passes:
                click.echo(
                    f"onex scm {verb}: refused by the merged-tree gate: {result.reason}: "
                    f"{result.detail}. It is done by {handled_by}.",
                    err=True,
                )
                sys.exit(_EXIT_GATE_NO)
            click.echo(
                f"onex scm {verb}: the merged-tree gate passes for head {result.head_sha} "
                f"over base {result.base_head}. No merge was sent. {refusal}",
                err=True,
            )
            sys.exit(_EXIT_NOT_SERVED)

        return click.Command(
            verb,
            callback=run,
            hidden=True,
            help=f"Not served here; it is done by {handled_by}.",
            context_settings={
                "ignore_unknown_options": True,
                "allow_extra_args": True,
            },
            params=[
                click.Argument(["target"], required=False),
                click.Option(["--head-sha"]),
                click.Option(["--watcher-state"]),
                click.Option(["--merged-tree-check"]),
            ],
        )


__all__ = ["HandlerHandMergeGate"]
