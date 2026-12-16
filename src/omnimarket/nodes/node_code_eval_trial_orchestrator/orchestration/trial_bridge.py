# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One context assignment through the existing code-eval legs.

Only freeze_task reads git and the trial configuration. From there each method
replays a short prefix of the same event chain, without dispatching anything.
The caller executes one work unit, persists its score and projects it later.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import yaml
from pydantic import BaseModel, model_validator

from omnimarket.enums.enum_eval_engine import EnumEvalEngine
from omnimarket.events.context_roi import (
    ModelAttemptReductionRow,
    ModelContextRoiRunResult,
)
from omnimarket.models.code_eval_trial.model_code_eval_overlay import (
    ModelCodeEvalRunnerOverlay,
)
from omnimarket.models.code_eval_trial.model_code_eval_run_closed import (
    ModelCodeEvalRunClosed,
)
from omnimarket.models.code_eval_trial.model_code_eval_run_request import (
    ModelCodeEvalArm,
    ModelCodeEvalCandidate,
    ModelCodeEvalRunRequest,
)
from omnimarket.models.code_eval_trial.model_code_eval_task_material import (
    ModelCodeEvalTaskMaterial,
    task_key_for,
)
from omnimarket.models.enum_code_score import EnumCodeScoreVerdict
from omnimarket.models.eval_suite_census.committed_suite import load_committed_suite
from omnimarket.models.model_code_score import (
    ModelCodeScored,
    ModelCodeScoreOverlay,
    ModelCodeScoreRequest,
    ModelCodeScoreTimings,
    ModelCodeScoreVerdict,
)
from omnimarket.models.model_delegated_code_edit import (
    EnumCodeEditStatus,
    ModelCodeEditResult,
)
from omnimarket.models.model_factor_arm import EnumArmLabel
from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.contract_config import (
    completion_bound_seconds,
    score_timeout_seconds,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.free_hosts import (
    StaticFreeHosts,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.leg import (
    CodeEvalLegConfig,
    CodeEvalLegPorts,
    CodeEvalLegResult,
    run_leg,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.suite_reader import (
    LOOP_REQUEST_TASK_MAX_CHARS,
    GitCodeEvalSuiteReader,
)


class ModelTrialMaterial(ModelCodeEvalTaskMaterial):
    """Private evidence. Only the emitted unit's draft may reach the provider."""

    config: CodeEvalLegConfig

    @model_validator(mode="after")
    def _single_turn(self) -> ModelTrialMaterial:
        runner = self.config.overlay
        if (
            runner.real_check_in_loop
            or runner.attempt_budgets != (1,)
            or runner.infra_retries
            or runner.max_turns != 1
            or self.seed_files
            or self.check_commands
            or self.context_paths
        ):
            raise ValueError("trial requires a single attempt without held inputs")
        return self


def freeze_task(
    repo: Path,
    *,
    ticket: str,
    base_commit: str,
    item_id: str,
    check_file: str,
    task_text: str,
    writable_globs: tuple[str, ...],
    context_pack_hash: str,
) -> ModelTrialMaterial:
    """Read the pinned suite's private checks, replacing all draft-visible fields."""
    trial = yaml.safe_load(
        Path(__file__).with_name("trial.yaml").read_text(encoding="utf-8")
    )
    config = CodeEvalLegConfig(
        overlay=ModelCodeEvalRunnerOverlay.model_validate(trial["runner"]),
        score_overlay=ModelCodeScoreOverlay.model_validate(trial["score"]),
        completion_bound_seconds=completion_bound_seconds(),
        score_timeout_seconds=score_timeout_seconds(),
    )
    (repository,) = config.score_overlay.repo_roots
    (task,) = (
        t
        for t in load_committed_suite().tasks
        if t.contract_id == ticket
        and t.base_commit == base_commit
        and t.repository == repository.split("/")[-1]
    )
    candidate = ModelCodeEvalCandidate(
        repository=repository, merge_commit=task.merge_commit, contract_id=ticket
    )
    # The committed suite uses the short repository name, work units require owner/name.
    reader = GitCodeEvalSuiteReader(
        score_overlay=config.score_overlay.model_copy(
            update={"repo_roots": {repository: str(repo)}}
        ),
        max_task_chars=LOOP_REQUEST_TASK_MAX_CHARS,
        recorded_tasks=(task.model_copy(update={"repository": repository}),),
    )
    (raw,) = reader.read((candidate,))
    if (
        raw.excluded_reason
        or raw.base_commit != base_commit
        or not raw.held_diff
        or tuple(f.path for f in raw.check_files) != task.check_files
        or item_id not in raw.check_item_ids
        or check_file not in task.check_files
    ):
        raise ValueError(f"incomplete held evidence: {raw.excluded_reason or ticket}")
    visible = "\n".join((task_text, *writable_globs))
    private = (
        task.merge_commit,
        *task.held_paths,
        *task.check_files,
        *raw.check_item_ids,
    )
    if not writable_globs or any(hint in visible for hint in private):
        raise ValueError("draft contains held hints or has no scope")
    frozen = ModelTrialMaterial.model_validate(
        {
            **raw.model_dump(),
            "config": config,
            "task_text": task_text,
            "check_item_ids": (item_id,),
            "check_files": tuple(f for f in raw.check_files if f.path == check_file),
            "writable_globs": writable_globs,
            "context_pack_hash": context_pack_hash,
            "seed_files": (),
            "check_commands": (),
            "context_paths": (),
        }
    )
    evidence = frozen.model_dump(mode="json", exclude={"material_hash"})
    digest = hashlib.sha256(
        json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return frozen.model_copy(update={"material_hash": digest})


def _only[T: BaseModel](leg: CodeEvalLegResult, kind: type[T]) -> T:
    (event,) = (e for e in leg.emitted if isinstance(e, kind))
    return event


def _answer(request: ModelCodeScoreRequest, passed: bool) -> ModelCodeScored:
    checks = EnumCodeScoreVerdict.PASS if passed else EnumCodeScoreVerdict.FAIL_CHECK
    if not request.draft_diff.strip():
        if passed:
            raise ValueError("empty draft cannot pass")
        checks = EnumCodeScoreVerdict.FAIL_NO_DIFF
    return ModelCodeScored(
        correlation_id=request.correlation_id,
        repo=request.repo,
        base_commit=request.base_commit,
        draft_diff_sha256=hashlib.sha256(request.draft_diff.encode()).hexdigest(),
        try_identity=request.try_identity,
        gate_accepted=None,
        verdict=ModelCodeScoreVerdict(checks=checks),
        timings=ModelCodeScoreTimings(),
    )


@dataclass(frozen=True)
class TrialBridge:
    """A single-model, single-attempt native run. Replicates have distinct run ids."""

    material: ModelTrialMaterial
    run_id: UUID
    model: str
    backend_id: str
    model_revision: str
    context_arm: str
    replicate: int
    replicate_count: int
    control_passed: bool

    def read(
        self, candidates: Sequence[ModelCodeEvalCandidate]
    ) -> tuple[ModelCodeEvalTaskMaterial, ...]:
        (candidate,) = candidates
        if (
            task_key_for(candidate) != self.material.task_key
            or candidate.repository != self.material.repository
        ):
            raise ValueError("assignment does not match frozen task")
        return (self.material,)

    def _leg(
        self, event: BaseModel, prior: CodeEvalLegResult | None = None
    ) -> CodeEvalLegResult:
        return run_leg(
            prior.row if prior else None,
            event,
            # A logical clock for ordered messages. No timeout or duration is inferred.
            now=datetime.fromtimestamp(0, UTC),
            config=self.material.config,
            ports=CodeEvalLegPorts(
                suite_reader=self, free_hosts=StaticFreeHosts(("local",))
            ),
        )

    def _dispatch(self) -> CodeEvalLegResult:
        if not self.control_passed:
            raise ValueError("held control failed")
        if not self.model_revision:
            raise ValueError("trial requires a pinned model revision")
        candidate = ModelCodeEvalCandidate(
            repository=self.material.repository,
            merge_commit=self.material.contract.revision,
            contract_id=Path(self.material.contract.path).stem,
        )
        start = self._leg(
            ModelCodeEvalRunRequest(
                correlation_id=self.run_id,
                tenant_id="lab",
                harness_revision="context-trial-v1",
                publish_cells=False,
                candidates=(candidate,),
                arms=(
                    ModelCodeEvalArm(
                        model=self.model,
                        backend_id=self.backend_id,
                        engine=EnumEvalEngine.LOCAL,
                    ),
                ),
                context_arm=EnumArmLabel(self.context_arm),
                replicate=self.replicate,
                replicate_count=self.replicate_count,
                context_pack_hash=self.material.context_pack_hash,
            )
        )
        control = _only(start, ModelCodeScoreRequest)
        return self._leg(_answer(control, self.control_passed), start)

    def prepare_unit(self) -> ModelLabWorkUnitRequest:
        return _only(self._dispatch(), ModelLabWorkUnitRequest)

    def _receipt(self, diff: str) -> CodeEvalLegResult:
        dispatched = self._dispatch()
        unit = _only(dispatched, ModelLabWorkUnitRequest)
        receipt = ModelLabWorkUnitReceipt(
            work_unit_id=unit.work_unit_id,
            target_host=unit.target_host,
            host=unit.target_host,
            repo=unit.repo,
            commit_sha=unit.commit_sha,
            lane=unit.lane,
            kind=unit.kind,
            status=EnumLabWorkUnitStatus.COMPLETED,
            exit_code=0,
            diff=diff,
            code_edit_result=ModelCodeEditResult(
                loop_run_id=unit.work_unit_id,
                turns=1,
                model_revision=self.model_revision,
                status=EnumCodeEditStatus.ACCEPTED
                if diff.strip()
                else EnumCodeEditStatus.NO_CHANGE,
            ),
        )
        return self._leg(receipt, dispatched)

    def score_request(self, diff: str) -> ModelCodeScoreRequest:
        return _only(self._receipt(diff), ModelCodeScoreRequest)

    def score_event(self, diff: str, passed: bool) -> ModelCodeScored:
        return _answer(self.score_request(diff), passed)

    def project(self, diff: str, event: ModelCodeScored) -> ModelAttemptReductionRow:
        """Rebuild the score request and verify its binding before reducing the event."""
        receipt = self._receipt(diff)
        request = _only(receipt, ModelCodeScoreRequest)
        if event != _answer(request, event.verdict.checks == EnumCodeScoreVerdict.PASS):
            raise ValueError("score does not match assignment, draft or try")
        result = self._leg(event, receipt)
        closed = _only(result, ModelCodeEvalRunClosed)
        if (
            closed.abandoned
            or closed.void_reason
            or closed.model_revisions != {self.model: self.model_revision}
        ):
            raise ValueError("trial did not close on pinned revision")
        (row,) = _only(result, ModelContextRoiRunResult).rows
        return row
