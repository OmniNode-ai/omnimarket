# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Context treatments, replicates, ordinals and infrastructure retries are independent axes."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import product
from uuid import UUID

import pytest
from pydantic import ValidationError

from omnimarket.models.code_eval_trial.model_code_eval_run_request import (
    ModelCodeEvalCandidate,
    ModelCodeEvalRunRequest,
)
from omnimarket.models.code_eval_trial.model_code_eval_task_material import (
    ModelCodeEvalTaskMaterial,
)
from omnimarket.models.enum_code_score import EnumCodeScoreSource, EnumCodeScoreVerdict
from omnimarket.models.model_code_score import ModelCodeScored
from omnimarket.models.model_factor_arm import EnumArmLabel, ModelFactorArm
from omnimarket.models.model_factor_matrix import (
    arm_by_label,
    build_code_eval_context_arms,
)
from omnimarket.nodes.node_projection_eval_results.handlers.eval_results_mapping import (
    code_try_items,
)
from omnimarket.nodes.node_projection_eval_results.models.model_eval_projection_io import (
    TOPIC_CODE_TRY,
    ModelEvalProjectionRequest,
)
from tests.nodes.node_code_eval_trial_orchestrator.orchestrator_support import (
    REVISION,
    InMemorySuiteReader,
    leg_config,
    make_bus,
    run_request,
    scored_event,
)

pytestmark = pytest.mark.unit


class _Suite(InMemorySuiteReader):
    def __init__(self, digest: str) -> None:
        super().__init__()
        self.digest = digest

    def read(
        self, candidates: Iterable[ModelCodeEvalCandidate]
    ) -> tuple[ModelCodeEvalTaskMaterial, ...]:
        (task,) = super().read(candidates)
        return (task.model_copy(update={"context_pack_hash": self.digest}),)


def _assignment(label: str, replicate: int) -> ModelCodeEvalRunRequest:
    data = run_request(1, 1).model_dump()
    data["arms"][0]["engine"] = "local"
    return ModelCodeEvalRunRequest.model_validate(
        {
            **data,
            "context_arm": label,
            "context_pack_hash": "a" * 64 if label != "off" else "",
            "replicate": replicate,
            "replicate_count": 3,
        }
    )


@pytest.mark.parametrize("replicate", [-1, 3, True])
def test_bounds_checked_against_declared_count_before_dispatch(replicate: int) -> None:
    with pytest.raises(ValidationError, match="replicate"):
        _assignment("off", replicate)


def test_distractor_is_always_a_negative_control() -> None:
    arm = arm_by_label(build_code_eval_context_arms(), EnumArmLabel.DISTRACTOR)
    assert arm.is_negative_control
    with pytest.raises(ValidationError, match="is_negative_control"):
        ModelFactorArm(label=EnumArmLabel.DISTRACTOR)


def test_no_silent_fallback_if_context_is_missing_or_changes_before_dispatch() -> None:
    request = _assignment("exemplar_only", 1)
    with pytest.raises(ValidationError, match="context_pack_hash"):
        ModelCodeEvalRunRequest.model_validate(
            {**request.model_dump(), "context_pack_hash": ""}
        )
    reader = _Suite(request.context_pack_hash)
    bus = make_bus(reader=reader)
    bus.send(request)
    reader.digest = ""
    with pytest.raises(ValueError, match="frozen run assignment"):
        bus.send(bus.queue.pop())
    assert not bus.units


def test_nine_assignments_project_to_matching_distinct_trace_keys() -> None:
    # Isolated runs intentionally reuse the run id, so the other identity fields must suffice.
    unit_ids, sequences, row_ids, event_ids = set(), set(), set(), set()
    for label, replicate in product(("off", "exemplar_only", "distractor"), range(3)):
        request = _assignment(label, replicate)
        bus = make_bus(
            reader=_Suite(request.context_pack_hash),
            config=leg_config(attempt_budgets=(1,)),
        )
        bus.send(ModelCodeEvalRunRequest.model_validate_json(request.model_dump_json()))
        bus.drain(redeliver=True)
        (unit,) = bus.units
        _, score = bus.scores
        assert (score.try_identity.context_arm, score.try_identity.replicate) == (
            label,
            replicate,
        )
        _, result = bus.projection
        (row,) = result.rows
        assert row.context_pack_hash == request.context_pack_hash
        items, refused = code_try_items(
            ModelEvalProjectionRequest(
                topic=TOPIC_CODE_TRY,
                payload=result.model_dump(mode="json"),
                observed_at=bus.now,
                tenant_id=request.tenant_id,
            )
        )
        assert not refused
        (item,) = items
        assert (item.context_arm, item.replicate) == (label, replicate)
        assert {part.event_id for part in bus.parts} == {item.event_id}
        unit_ids.add(unit.work_unit_id)
        sequences.add(row.sequence_id)
        row_ids.add(row.correlation_id)
        event_ids.add(item.event_id)
    assert len(unit_ids) == len(sequences) == len(row_ids) == len(event_ids) == 9


def test_rescore_rejects_foreign_and_late_events_without_consuming_the_retry() -> None:
    request = _assignment("exemplar_only", 2)
    bus = make_bus(
        reader=_Suite(request.context_pack_hash), config=leg_config(infra_retries=1)
    )
    bus.send(request)
    bus.send(bus.queue.pop())
    bus.send(bus.queue.pop())
    first = bus.queue.pop()
    assert isinstance(first, ModelCodeScored)
    for changed in (
        {"replicate": 1},
        {"context_arm": "distractor"},
        {"try_ordinal": 2},
        {"attempt": 1},
    ):
        assert not bus.send(
            first.model_copy(
                update={"try_identity": first.try_identity.model_copy(update=changed)}
            )
        )
    assert not bus.send(first.model_copy(update={"draft_diff_sha256": "b" * 64}))
    assert not bus.send(first.model_copy(update={"correlation_id": UUID(int=888)}))
    assert not bus.parts
    bus.send(
        scored_event(
            bus.scores[-1], EnumCodeScoreVerdict.UNSCORABLE, EnumCodeScoreSource.ENV
        )
    )
    retry = bus.scores[-1]
    assert retry.try_identity.attempt == 1
    assert retry.try_identity.try_ordinal == first.try_identity.try_ordinal
    assert not bus.send(first)
    bus.send(scored_event(retry, EnumCodeScoreVerdict.PASS, None))
    _, result = bus.rows
    assert result.model_revision == REVISION
    assert result.final_success
