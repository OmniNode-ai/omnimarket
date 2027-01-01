# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which waiting run is freed and which cancelled run starts again (OMN-28167).

Pure: everything it knows is in the request.

- **A run that waits.** GitHub lists a run its concurrency group holds back as
  ``pending``. When its newest attempt has waited longer than
  ``cancel_after_seconds``, each older queued or in-progress run of the same
  workflow and PR is cancelled; past ``force_cancel_after_seconds`` by force,
  since a run whose ``always()`` jobs go on outlives a plain cancel
  (omnimarket#9961, run 53201871819 held 53202423110).
- **A cancelled run.** It starts again when its head is the live head of its open
  PR, it is the newest run of its workflow there, no other run of that workflow
  at the head is unfinished, and it has an attempt left (omnimarket#9964: a rerun
  of an old head cancelled the live head's run).
"""

from __future__ import annotations

from datetime import datetime
from importlib.resources import files

import yaml

from omnimarket.enums.enum_superseded_reason import EnumSupersededReason
from omnimarket.nodes.node_superseded_run_cancel_effect.models.model_run_line import (
    ModelRunLineDecision,
    ModelRunLineRequest,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.models.model_superseded_run import (
    ModelSupersededRun,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.models.model_workflow_run_fact import (
    ModelWorkflowRunFact,
)

_RULES: dict[str, int] = yaml.safe_load(
    (
        files("omnimarket.nodes.node_superseded_run_cancel_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["run_rules"]
_CANCEL_AFTER_S = int(_RULES["cancel_after_seconds"])
_FORCE_AFTER_S = int(_RULES["force_cancel_after_seconds"])
_MAX_ATTEMPTS = int(_RULES["max_attempts"])
_MAX_CHANGES_READ = int(_RULES["max_changes_read"])
_PULL_REQUEST = "pull_request"
_PENDING = "pending"
_CANCELLED = "cancelled"


class HandlerRunLineDecide:
    """COMPUTE: free the run that waits, start the cancelled live run again."""

    def handle(self, request: ModelRunLineRequest) -> ModelRunLineDecision:
        candidates = tuple(
            run
            for run in sorted(request.cancelled, key=self._order, reverse=True)
            if self._may_start(run, (*request.live, *request.cancelled))
        )
        return ModelRunLineDecision(
            cancel=self._cancels(request),
            candidates=candidates,
            changes_to_read=tuple(
                dict.fromkeys(run.pr_numbers[0] for run in candidates)
            )[:_MAX_CHANGES_READ],
            restart=tuple(
                run
                for run in candidates
                if request.live_heads.get(run.pr_numbers[0]) == run.head_sha
                and self._still_cancelled(run, request.head_runs)
                and self._may_start(run, request.head_runs)
            ),
        )

    def _cancels(self, request: ModelRunLineRequest) -> tuple[ModelSupersededRun, ...]:
        """The superseded runs, and each older run a newer one waited behind past the limit."""
        chosen = {run.run_id: run for run in request.superseded}
        for run in request.live:
            waiting = [
                newer
                for newer in request.live
                if run.status != _PENDING
                and newer.status == _PENDING
                and self._same_line(run, newer)
                and self._order(run) < self._order(newer)
            ]
            waited = max((self._waited(w, request.now) for w in waiting), default=0.0)
            if waited <= _CANCEL_AFTER_S:
                continue
            row = chosen.get(run.run_id) or ModelSupersededRun(
                run_id=run.run_id,
                workflow_name=run.workflow_name,
                event=run.event,
                head_sha=run.head_sha,
                reason=EnumSupersededReason.HELD_NEWER_RUN,
                pr_number=run.pr_numbers[0],
                current_head_sha=max(waiting, key=self._order).head_sha,
            )
            chosen[run.run_id] = row.model_copy(
                update={"forced": waited > _FORCE_AFTER_S}
            )
        return tuple(sorted(chosen.values(), key=lambda row: row.run_id))

    def _may_start(
        self, run: ModelWorkflowRunFact, others: tuple[ModelWorkflowRunFact, ...]
    ) -> bool:
        """No listed run of its line is newer, or unfinished at the same head; an attempt is left."""
        return (
            run.event == _PULL_REQUEST
            and run.conclusion == _CANCELLED
            and len(run.pr_numbers) == 1
            and run.run_attempt < _MAX_ATTEMPTS
            and not any(
                other.run_id != run.run_id
                and self._same_line(run, other)
                and (
                    self._order(other) > self._order(run)
                    or (other.status != "completed" and other.head_sha == run.head_sha)
                )
                for other in others
            )
        )

    @staticmethod
    def _still_cancelled(
        run: ModelWorkflowRunFact, head_runs: tuple[ModelWorkflowRunFact, ...]
    ) -> bool:
        """The later read of the head's runs still shows it cancelled at the same attempt."""
        return any(
            r.run_id == run.run_id
            and r.conclusion == _CANCELLED
            and r.run_attempt == run.run_attempt
            for r in head_runs
        )

    @staticmethod
    def _same_line(older: ModelWorkflowRunFact, newer: ModelWorkflowRunFact) -> bool:
        """Pull request runs of one workflow, every PR of the first also one of the second's."""
        return (
            older.event == newer.event == _PULL_REQUEST
            and 0 < older.workflow_id == newer.workflow_id
            and bool(older.pr_numbers)
            and set(older.pr_numbers) <= set(newer.pr_numbers)
        )

    @staticmethod
    def _order(run: ModelWorkflowRunFact) -> tuple[str, int]:
        return (run.created_at, run.run_id)

    @staticmethod
    def _waited(run: ModelWorkflowRunFact, now: datetime) -> float:
        """Seconds since the newest attempt began; 0 when its stamp cannot be read."""
        try:
            since = datetime.fromisoformat(run.run_started_at or run.created_at)
            return (now - since).total_seconds()
        except (TypeError, ValueError):
            return 0.0
