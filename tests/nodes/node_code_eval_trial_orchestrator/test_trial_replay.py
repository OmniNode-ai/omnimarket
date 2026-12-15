# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Independent golden and error chains. No git history, live routing or test answers required."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from omnimarket.models.model_factor_arm import EnumArmLabel
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial import (
    design,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_bridge import (
    ModelTrialMaterial,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_context import (
    ContextItem,
    PreparedContext,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_evidence import (
    ModelAssignment,
    ModelControl,
    ModelReceipt,
    ModelTrialPlan,
    assignment_id,
    deliver,
    digest,
    initialize,
    read_evidence,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_provider import (
    TrialReply,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_report import (
    project,
    replay,
    verify_offline,
)
from tests.nodes.node_code_eval_trial_orchestrator.orchestrator_support import (
    RUN_ID,
    InMemorySuiteReader,
    candidates,
    leg_config,
)

pytestmark = pytest.mark.unit


def _chain(*, missing: bool = False) -> tuple[ModelTrialPlan, dict[UUID, ModelReceipt]]:
    settings = design()
    (candidate,) = candidates(1)
    (task,) = InMemorySuiteReader().read((candidate,))
    criterion = f"{candidate.contract_id}/AC2@{candidate.merge_commit}"
    assignments = []
    receipts = {}
    for arm, kinds, outcomes in (
        (EnumArmLabel.OFF, (), (False, True, False)),
        (
            EnumArmLabel.EXEMPLAR_ONLY,
            ("contract", "handler", "fixture"),
            (True, False, True),
        ),
        (EnumArmLabel.DISTRACTOR, ("distractor",), (False, False, True)),
    ):
        entries = tuple(
            ContextItem(k, k, task.base_commit, digest(k), 1, 1)
            for k in ("task", *kinds, "source")
        )
        context = PreparedContext(
            task.task_text + str(kinds), task.writable_globs, entries[:-1]
        )
        material = ModelTrialMaterial.model_validate(
            {
                **task.model_dump(),
                "task_text": context.task_text,
                "context_pack_hash": context.context_pack_hash,
                "check_commands": (),
                "seed_files": (),
                "context_paths": (),
                "config": leg_config(attempt_budgets=(1,), max_turns=1),
            }
        )
        for index, passed in enumerate(outcomes):
            run = assignment_id(RUN_ID, settings, criterion, arm, index)
            text = f"edit {arm} {index}"
            invalid = missing and arm == EnumArmLabel.EXEMPLAR_ONLY
            a = ModelAssignment(
                run_id=run,
                arm=arm,
                replicate=index,
                material=None if invalid else material,
                manifest=() if invalid else entries,
                request_hash="" if invalid else digest(context.task_text),
                fixture_hash=None if invalid else digest(text),
                invalid="missing_context" if invalid else None,
            )
            assignments.append(a)
            if invalid:
                receipts[run] = ModelReceipt(
                    run_id=run,
                    call_id=a.call_id,
                    request_hash="",
                    reply=None,
                    reason="missing_context",
                )
            else:
                event = a.bridge(settings).score_event(text, passed)
                receipts[run] = ModelReceipt(
                    run_id=run,
                    call_id=a.call_id,
                    request_hash=a.request_hash,
                    reply=TrialReply(text, None, None, None),
                    diff=text,
                    event=event,
                    reason="passed" if passed else "check_failed",
                )
    return ModelTrialPlan(
        experiment=RUN_ID,
        design=settings,
        mode="synthetic",
        ticket=candidate.contract_id,
        criterion=criterion,
        toolchain="fixture",
        base=ModelControl(passed=False, tests=2, failed=1, reason="check_failed"),
        accepted=ModelControl(passed=True, tests=2, failed=0, reason="passed"),
        assignments=tuple(assignments),
    ), receipts


def _save(path: Path, *, missing: bool = False) -> None:
    plan, receipts = _chain(missing=missing)
    initialize(path, plan)
    for a in reversed(plan.assignments):
        deliver(path, a, receipts[a.run_id])
    deliver(path, a, receipts[a.run_id])


def test_reordered_duplicate_and_cold_replay(tmp_path: Path) -> None:
    path = tmp_path / "private.db"
    _save(path)
    report = verify_offline(path)
    assert report == replay(path)
    assert report["assigned"] == report["received"] == 9
    assert report["promotion_allowed"] is False
    arms = report["arms"]
    assert isinstance(arms, dict)
    assert [arms[k]["passed"] for k in ("off", "exemplar_only", "distractor")] == [
        1,
        2,
        1,
    ]
    assert all(
        row["cost_usd"] is None and row["tokens"] is None for row in arms.values()
    )
    assert not path.stat().st_mode & 0o077
    with pytest.raises(FileExistsError):
        initialize(path, read_evidence(path)[0])


def test_missing_exemplar_is_counted_and_gate_stays_closed(tmp_path: Path) -> None:
    path = tmp_path / "invalid.db"
    _save(path, missing=True)
    result = replay(path)
    assert result["assigned"] == result["received"] == 9
    arms = result["arms"]
    assert isinstance(arms, dict)
    row = arms["exemplar_only"]
    assert row["outcomes"] == {"missing_context": 3}
    assert row["scored"] == 0
    assert row["cost_usd"] is None
    with pytest.raises(ValueError, match="complete"):
        verify_offline(path)


def test_partial_evidence_and_corruption(tmp_path: Path) -> None:
    path = tmp_path / "partial.db"
    plan, receipts = _chain()
    initialize(path, plan)
    a = plan.assignments[0]
    r = receipts[a.run_id]
    deliver(path, a, r)
    assert replay(path)["received"] == 1
    with pytest.raises(ValueError, match="complete"):
        verify_offline(path)
    with pytest.raises(ValueError, match="conflicting"):
        deliver(path, a, r.model_copy(update={"reason": "passed"}))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE receipts SET binding='changed'")
    with pytest.raises(ValueError, match="binding"):
        replay(path)


def test_crossed_live_replies_fail_even_when_both_scores_fail() -> None:
    plan, receipts = _chain()
    plan = plan.model_copy(update={"mode": "live"})
    bound = {}
    for key, r in receipts.items():
        assert r.reply
        reply = replace(
            r.reply,
            request_id=str(r.call_id),
            output_hash=hashlib.sha256(r.reply.text.encode()).hexdigest(),
        )
        bound[key] = r.model_copy(update={"reply": reply})
    assert project(plan, bound)["received"] == 9
    a, b = (plan.assignments[i].run_id for i in (0, 2))
    bound[a], bound[b] = (
        bound[a].model_copy(update={"reply": bound[b].reply}),
        bound[b].model_copy(update={"reply": bound[a].reply}),
    )
    with pytest.raises(ValueError, match="another call"):
        project(plan, bound)
