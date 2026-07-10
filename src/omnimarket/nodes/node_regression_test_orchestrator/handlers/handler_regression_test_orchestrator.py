# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Regression-test ORCHESTRATOR handler (OMN-13616).

Canonical home for the SEA regression suite. The SEA ``regression/runner.py``
had two paths: ``_run_live`` (called the imperative DelegationExecutor) and
``_run_replay`` (replayed cached LLM responses, deterministic, CI mode). Only
the **replay** path is migrated: the canonical node replays a recorded event
corpus deterministically and never does live generation, never does I/O.

``handle(payload)`` is pure and deterministic:

  1. For each task, look up the recorded attempt-1 output (SEA replay keyed on
     ``(task_id, attempt)``); ``passed = bool(output)`` — exactly the SEA
     ``_run_replay`` semantics. ``samples_per_task == 1`` marks results
     provisional (single stochastic run).
  2. Aggregate the per-task outcomes into the single canonical
     :class:`ModelExperimentResult` (OMN-13613) and return it directly. No I/O,
     no live providers, no in-process loop.

``handle()`` returns the typed ``ModelExperimentResult`` directly (OMN-14242
thin canonical shape -- no ``ModelHandlerOutput`` envelope, no manual
``ModelEventEnvelope`` construction in the handler; the runtime publishes this
return value on the contract's declared terminal topic
(``onex.evt.omnimarket.regression-suite-completed.v1``, both ``terminal_event``
and the sole ``event_bus.publish_topics`` entry)).
"""

from __future__ import annotations

from decimal import Decimal

from omnibase_core.enums.enum_experiment_status import EnumExperimentStatus
from omnibase_core.enums.enum_experiment_type import EnumExperimentType
from omnibase_core.models.experiment.model_experiment_cost import ModelExperimentCost
from omnibase_core.models.experiment.model_experiment_evidence_ref import (
    ModelExperimentEvidenceRef,
)
from omnibase_core.models.experiment.model_experiment_result import (
    ModelExperimentResult,
)
from omnibase_core.models.experiment.model_experiment_score import ModelExperimentScore

from omnimarket.nodes.node_regression_test_orchestrator.models.model_regression_result import (
    ModelRegressionResult,
)
from omnimarket.nodes.node_regression_test_orchestrator.models.model_regression_suite_start import (
    ModelRegressionSuiteStart,
)

HANDLER_ID = "regression-test-orchestrator"


def replay_results(
    start: ModelRegressionSuiteStart,
) -> tuple[ModelRegressionResult, ...]:
    """Deterministically replay each task against the recorded corpus.

    Preserves SEA ``_run_replay`` semantics: the corpus is keyed ``(task_id,
    attempt)`` and only attempt 1 is consulted; ``passed = bool(output)``. A task
    with no matching entry replays as a failed task (empty output).
    """
    provisional = start.samples_per_task == 1
    replay_map = {(e.task_id, e.attempt): e.output for e in start.replay_corpus}
    results: list[ModelRegressionResult] = []
    for task in start.tasks:
        output = replay_map.get((task.task_id, 1), "")
        results.append(
            ModelRegressionResult(
                task_id=task.task_id,
                passed=bool(output),
                attempt_count=1,
                tier_used="replay",
                samples_per_task=start.samples_per_task,
                provisional=provisional,
            )
        )
    return tuple(results)


def aggregate_experiment_result(
    start: ModelRegressionSuiteStart,
    results: tuple[ModelRegressionResult, ...],
) -> ModelExperimentResult:
    """Fold per-task replay outcomes into the canonical ModelExperimentResult.

    ``score`` is the pass fraction over the replayed tasks (a fixed-suite replay
    is never empty, but an explicitly empty suite scores 0.0 and is reported
    FAILED rather than dividing by zero). ``cost`` sums the per-task USD cost
    (0.0 for a pure replay). ``status`` is COMPLETED when every task passed,
    FAILED otherwise.
    """
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    score_value = (passed / total) if total else 0.0
    cost_total = sum((Decimal(str(r.total_cost_usd)) for r in results), Decimal("0"))
    status = (
        EnumExperimentStatus.COMPLETED
        if total and passed == total
        else EnumExperimentStatus.FAILED
    )
    return ModelExperimentResult(
        experiment_id=start.experiment_id,
        experiment_type=EnumExperimentType.REGRESSION_TEST,
        run_id=start.run_id,
        correlation_id=start.correlation_id,
        runtime_identity=start.runtime_identity,
        score=ModelExperimentScore(value=score_value, scale_max=1.0),
        cost=ModelExperimentCost(cost_usd=cost_total),
        status=status,
        evidence_ref=ModelExperimentEvidenceRef(evidence_id=start.run_id),
    )


class HandlerRegressionTestOrchestrator:
    """Canonical orchestrator: deterministic regression replay -> experiment result."""

    async def handle(self, payload: ModelRegressionSuiteStart) -> ModelExperimentResult:
        """Replay the regression suite and return the canonical experiment result."""
        results = replay_results(payload)
        return aggregate_experiment_result(payload, results)


__all__ = [
    "HANDLER_ID",
    "HandlerRegressionTestOrchestrator",
    "aggregate_experiment_result",
    "replay_results",
]
