# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The same frozen assignment through dispatch, durable score and cold projection."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest

from omnimarket.models.enum_code_score import EnumCodeScoreVerdict
from omnimarket.models.eval_suite_census.committed_suite import load_committed_suite
from omnimarket.models.model_code_score import ModelCodeScoreCheckFile, ModelCodeScored
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.suite_reader import (
    GitCodeEvalSuiteReader,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_bridge import (
    ModelTrialMaterial,
    TrialBridge,
    freeze_task,
)
from tests.nodes.node_code_eval_trial_orchestrator.orchestrator_support import (
    RUN_ID,
    InMemorySuiteReader,
    candidates,
    leg_config,
)

pytestmark = pytest.mark.unit


def _bridge() -> TrialBridge:
    (task,) = InMemorySuiteReader().read(candidates(1))
    material = ModelTrialMaterial.model_validate(
        {
            **task.model_dump(),
            "context_pack_hash": "a" * 64,
            "check_commands": (),
            "seed_files": (),
            "context_paths": (),
            "config": leg_config(attempt_budgets=(1,), max_turns=1),
        }
    )
    return TrialBridge(
        material=material,
        run_id=RUN_ID,
        model="local-model",
        backend_id="local-backend",
        model_revision="rev-test",
        context_arm="distractor",
        replicate=2,
        replicate_count=3,
        control_passed=True,
    )


def test_only_frozen_draft_is_dispatched_and_replay_is_cold() -> None:
    bridge = _bridge()
    unit = bridge.prepare_unit()
    draft = unit.code_draft
    assert draft is not None
    assert draft.task == bridge.material.task_text
    assert not draft.seed_files
    assert not draft.context_paths
    assert bridge.material.held_diff not in unit.model_dump_json()
    assert all(
        f.path not in unit.model_dump_json() for f in bridge.material.check_files
    )
    diff = "candidate diff"
    event = bridge.score_event(diff, passed=True)
    assert event.try_identity.model_arm == bridge.model
    assert event.try_identity.context_arm == bridge.context_arm
    assert event.try_identity.replicate == 2
    assert event.try_identity.try_ordinal == 1
    cold = replace(
        bridge,
        material=ModelTrialMaterial.model_validate_json(
            bridge.material.model_dump_json()
        ),
    )
    assert cold.prepare_unit() == unit
    row = cold.project(
        diff, ModelCodeScored.model_validate_json(event.model_dump_json())
    )
    assert row == bridge.project(diff, event)
    assert row.run_id == str(RUN_ID)
    assert row.row_kind == "try"
    assert row.final_success
    assert row.first_pass_success
    assert row.replicate == 2
    assert row.model_revision == bridge.model_revision
    assert row.context_factor_subset == "distractor"
    assert row.context_pack_hash == bridge.material.context_pack_hash


def test_control_failure_refuses_dispatch_and_blank_diff_cannot_pass() -> None:
    bridge = _bridge()
    with pytest.raises(ValueError, match="control"):
        replace(bridge, control_passed=False).prepare_unit()
    event = bridge.score_event("", passed=False)
    assert event.verdict.checks == EnumCodeScoreVerdict.FAIL_NO_DIFF
    assert not bridge.project("", event).final_success
    with pytest.raises(ValueError, match="empty"):
        bridge.score_event("", passed=True)


def test_swap_rejects_even_when_verdict_and_draft_are_identical() -> None:
    bridge = _bridge()
    event = bridge.score_event("candidate", passed=False)
    for other in (
        replace(bridge, replicate=1),
        replace(bridge, context_arm="exemplar_only"),
        replace(bridge, run_id=UUID(int=42)),
    ):
        with pytest.raises(ValueError, match="score"):
            other.project("candidate", event)
    with pytest.raises(ValueError, match="score"):
        bridge.project("different", event)


def test_freeze_selects_only_the_judged_check_and_strips_held_scope(
    tmp_path: Path,
) -> None:
    # This census row binds more than one criterion; only one was exercised.
    (entry,) = (t for t in load_committed_suite().tasks if t.contract_id == "OMN-23489")
    (task,) = InMemorySuiteReader().read(candidates(1))
    private = task.model_copy(
        update={
            "base_commit": entry.base_commit,
            "check_files": tuple(
                ModelCodeScoreCheckFile(
                    path=p, sha256="a" * 64, revision=entry.merge_commit
                )
                for p in entry.check_files
            ),
            "check_item_ids": tuple(c.item_id for c in entry.checks),
            "writable_globs": entry.held_paths,
        }
    )

    def freeze(text: str) -> ModelTrialMaterial:
        return freeze_task(
            tmp_path,
            ticket=entry.contract_id,
            base_commit=entry.base_commit,
            check_file=entry.check_files[0],
            item_id=entry.checks[0].item_id,
            task_text=text,
            writable_globs=("src/handlers/*.py",),
            context_pack_hash="",
        )

    with patch.object(GitCodeEvalSuiteReader, "read", return_value=(private,)):
        frozen = freeze("task")
        with pytest.raises(ValueError, match="held hints"):
            freeze(entry.held_paths[0])
    assert frozen.check_item_ids == (entry.checks[0].item_id,)
    assert frozen.check_files == private.check_files[:1]
    assert frozen.task_text == "task"
    assert frozen.writable_globs == ("src/handlers/*.py",)
    assert not frozen.seed_files
    assert not frozen.context_paths
    assert not frozen.check_commands
