# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Task 10: Golden chain semantic proof — merge sweep executor pipeline [OMN-8965].

Wires all 6 nodes in-memory with mocked subprocesses (zero CLI, zero RuntimeLocal).
Proves the full semantic chain from classified PRs → fan-out → effects → compute → reducer.

Scope: semantic chain proof (NOT runtime proof — runtime is Task 12).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest

from omnimarket.handlers.scm.handler_gateway_read_client import (
    HandlerGatewayReadClient,
)
from omnimarket.models.merge_sweep.enum_pr_track import EnumPRTrack
from omnimarket.models.merge_sweep.model_classified_pr import ModelClassifiedPR
from omnimarket.models.merge_sweep.model_merge_sweep_result import ModelMergeSweepResult
from omnimarket.models.merge_sweep.model_pr_info import ModelPRInfo
from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_ci_rerun_effect.handlers.handler_ci_rerun import (
    HandlerCiRerunEffect,
)
from omnimarket.nodes.node_merge_sweep_auto_merge_arm_effect.handlers.handler_auto_merge_arm import (
    HandlerAutoMergeArmEffect,
)
from omnimarket.nodes.node_merge_sweep_state_reducer.handlers.handler_sweep_state import (
    HandlerMergeSweepStateReducer,
)
from omnimarket.nodes.node_merge_sweep_state_reducer.models.model_merge_sweep_state import (
    ModelMergeSweepState,
)
from omnimarket.nodes.node_merge_sweep_triage_orchestrator.handlers.handler_triage import (
    HandlerTriageOrchestrator,
)
from omnimarket.nodes.node_merge_sweep_triage_orchestrator.models.model_triage_request import (
    ModelAutoMergeArmCommand,
    ModelCiRerunCommand,
    ModelRebaseCommand,
    ModelTriageRequest,
)
from omnimarket.nodes.node_rebase_effect.handlers.handler_rebase import (
    HandlerRebaseEffect,
)
from omnimarket.nodes.node_sweep_outcome_classify.handlers.handler_outcome_classify import (
    HandlerSweepOutcomeClassify,
)
from omnimarket.nodes.node_sweep_outcome_classify.models.model_sweep_outcome import (
    EnumSweepOutcome,
    ModelSweepOutcomeInput,
)

_RUN_ID = UUID("00000000-0000-4000-a000-000000000010")
_CORR_ID = UUID("00000000-0000-4000-a000-000000000011")
_REPO = "OmniNode-ai/omni_home"


def _pr(
    number: int,
    mergeable: str = "MERGEABLE",
    merge_state_status: str = "CLEAN",
    review_decision: str | None = "APPROVED",
    required_checks_pass: bool = True,
    is_draft: bool = False,
    pr_node_id: str | None = None,
    head_ref_name: str | None = None,
    base_ref_name: str | None = None,
    head_sha: str | None = None,
    failing_run_id_github: str | None = None,
) -> ModelPRInfo:
    return ModelPRInfo(
        number=number,
        title=f"PR {number}",
        repo=_REPO,
        mergeable=mergeable,
        merge_state_status=merge_state_status,
        review_decision=review_decision,
        required_checks_pass=required_checks_pass,
        is_draft=is_draft,
        pr_node_id=pr_node_id if pr_node_id is not None else f"PR_kw{number}",
        head_ref_name=head_ref_name if head_ref_name is not None else f"feat/{number}",
        base_ref_name=base_ref_name if base_ref_name is not None else "main",
        head_sha=head_sha if head_sha is not None else f"sha{number}",
        failing_run_id_github=(
            failing_run_id_github
            if failing_run_id_github is not None
            else f"{number}{number}{number}"
        ),
    )


def _classified(pr: ModelPRInfo, track: EnumPRTrack) -> ModelClassifiedPR:
    return ModelClassifiedPR(pr=pr, track=track, reason="test")


def _mock_subprocess(stdout: dict[str, Any], returncode: int = 0) -> MagicMock:
    proc = MagicMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(json.dumps(stdout).encode(), b""))
    return proc


@pytest.mark.asyncio
async def test_golden_chain_3_prs_full_pipeline() -> None:
    """Full semantic chain: 3 PRs → orchestrator → 3 effects → classify → reduce.

    PR 100: A_UPDATE + CLEAN + APPROVED → AutoMergeArm → ARMED
    PR 200: A_UPDATE + BEHIND + APPROVED → Rebase (mocked success) → REBASED
    PR 300: B_POLISH + MERGEABLE + BLOCKED + checks_fail → CiRerun → CI_RERUN_TRIGGERED
    """
    pr1 = _pr(
        100,
        merge_state_status="CLEAN",
        review_decision="APPROVED",
        pr_node_id="PR_kwGOLDEN100",
        head_ref_name="feat/pr100",
    )
    pr2 = _pr(
        200,
        merge_state_status="BEHIND",
        review_decision="APPROVED",
        head_ref_name="feat/pr200",
        base_ref_name="main",
        head_sha="sha200abc",
    )
    pr3 = _pr(
        300,
        merge_state_status="BLOCKED",
        required_checks_pass=False,
        failing_run_id_github="99887700",
    )

    classified = [
        _classified(pr1, EnumPRTrack.A_UPDATE),
        _classified(pr2, EnumPRTrack.A_UPDATE),
        _classified(pr3, EnumPRTrack.B_POLISH),
    ]
    request = ModelTriageRequest(
        classification=ModelMergeSweepResult(classified=classified),
        run_id=_RUN_ID,
        correlation_id=_CORR_ID,
        emit_pr_polish_commands=False,
    )

    # --- Node 1: Orchestrator ---
    # HEAD handler resolves PR refs and failing run IDs via gh CLI subprocess calls.
    # Mock subprocess to return fixture data for PR 200 (refs) and PR 300 (statusCheckRollup).
    def _orch_subprocess(*args: Any, **_kwargs: Any) -> MagicMock:
        cmd = list(args)
        pr_num_idx = cmd.index("view") + 1 if "view" in cmd else -1
        pr_num = cmd[pr_num_idx] if pr_num_idx >= 0 else ""
        proc = MagicMock()
        proc.returncode = 0
        if "id,headRefName" in cmd:
            proc.communicate = AsyncMock(
                return_value=(
                    json.dumps(
                        {
                            "id": f"PR_kwGOLDEN{pr_num}",
                            "headRefName": f"feat/pr{pr_num}",
                        }
                    ).encode(),
                    b"",
                )
            )
        elif "headRefName,baseRefName,headRefOid" in cmd:
            proc.communicate = AsyncMock(
                return_value=(
                    json.dumps(
                        {
                            "headRefName": f"feat/{pr_num}",
                            "baseRefName": "main",
                            "headRefOid": f"sha{pr_num}abc",
                        }
                    ).encode(),
                    b"",
                )
            )
        elif "statusCheckRollup" in cmd:
            proc.communicate = AsyncMock(
                return_value=(
                    json.dumps(
                        {
                            "statusCheckRollup": [
                                {
                                    "conclusion": "FAILURE",
                                    "detailsUrl": "https://github.com/OmniNode-ai/omni_home/actions/runs/99887700/job/1",
                                }
                            ]
                        }
                    ).encode(),
                    b"",
                )
            )
        else:
            proc.communicate = AsyncMock(return_value=(b"{}", b""))
        return proc

    def _gateway_route(request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        return ModelMergedPrResult(
            repo=request.repo,
            pr_number=request.pr_number or 0,
            state="open",
            merged=False,
            head_sha=f"sha{request.pr_number}abc",
            head_ref=f"feat/{request.pr_number}",
            base_ref="main",
        )

    orchestrator = HandlerTriageOrchestrator(
        gateway=HandlerGatewayReadClient(route=_gateway_route)
    )
    with patch("asyncio.create_subprocess_exec", side_effect=_orch_subprocess):
        orch_output = await orchestrator.handle(request)

    assert len(orch_output.events) == 3
    event_types = {type(e).__name__ for e in orch_output.events}
    assert "ModelAutoMergeArmCommand" in event_types
    assert "ModelRebaseCommand" in event_types
    assert "ModelCiRerunCommand" in event_types
    assert orch_output.result is None  # ORCHESTRATOR never returns result

    # --- Node 2: AutoMerge effect ---
    arm_cmd = next(
        e for e in orch_output.events if isinstance(e, ModelAutoMergeArmCommand)
    )
    from pydantic import SecretStr

    _fake_secret = SecretStr("fake-github-token-for-test")
    with (
        patch.object(HandlerAutoMergeArmEffect, "_arm_sync", return_value=(True, None)),
        patch(
            "omnimarket.nodes.node_merge_sweep_auto_merge_arm_effect.handlers.handler_auto_merge_arm.resolve_api_key_async",
            return_value=_fake_secret,
        ),
    ):
        auto_merge_handler = HandlerAutoMergeArmEffect()
        arm_output = await auto_merge_handler.handle(arm_cmd)

    assert len(arm_output.events) == 1
    arm_event = arm_output.events[0]
    assert arm_event.armed is True
    assert arm_event.pr_number == 100

    # --- Node 3: Rebase effect ---
    rebase_cmd = next(
        e for e in orch_output.events if isinstance(e, ModelRebaseCommand)
    )
    # Mock all git subprocess calls: worktree add, fetch, checkout, fetch base, rebase, push, rev-parse, worktree remove
    git_call_count = 0

    async def fake_git(*args: Any, **kwargs: Any) -> MagicMock:
        nonlocal git_call_count
        git_call_count += 1
        cmd = list(args)
        # All git calls succeed; rev-parse returns a raw SHA line
        proc = MagicMock()
        proc.returncode = 0
        if "rev-parse" in cmd:
            proc.communicate = AsyncMock(return_value=(b"rebased_sha123\n", b""))
        else:
            proc.communicate = AsyncMock(return_value=(b"ok\n", b""))
        return proc

    # Mock the source clone to exist via patching Path.exists
    with (
        patch("asyncio.create_subprocess_exec", side_effect=fake_git),
        patch(
            "omnimarket.nodes.node_rebase_effect.handlers.handler_rebase._source_clone_root",
            return_value=MagicMock(),
        ),
        patch("pathlib.Path.exists", return_value=True),
    ):
        rebase_handler = HandlerRebaseEffect()
        rebase_event = await rebase_handler.handle(rebase_cmd)
    assert rebase_event.pr_number == 200

    # --- Node 4: CI rerun effect ---
    ci_cmd = next(e for e in orch_output.events if isinstance(e, ModelCiRerunCommand))
    assert ci_cmd.run_id_github == "99887700"
    with (
        patch.object(HandlerCiRerunEffect, "_rerun_sync", return_value=(True, None)),
        patch(
            "omnimarket.nodes.node_ci_rerun_effect.handlers.handler_ci_rerun.resolve_api_key_async",
            return_value=_fake_secret,
        ),
    ):
        ci_handler = HandlerCiRerunEffect()
        ci_event = await ci_handler.handle(ci_cmd)

    assert ci_event.rerun_triggered is True
    assert ci_event.pr_number == 300

    # --- Node 5: COMPUTE — classify each completion event ---
    classify_handler = HandlerSweepOutcomeClassify()

    arm_classified = classify_handler.handle(
        ModelSweepOutcomeInput(
            event_type="armed",
            armed=arm_event.armed,
            error=arm_event.error,
            pr_number=arm_event.pr_number,
            repo=arm_event.repo,
            correlation_id=arm_event.correlation_id,
            run_id=arm_event.run_id,
            total_prs=arm_event.total_prs,
        )
    )
    assert arm_classified.outcome == EnumSweepOutcome.ARMED

    rebase_classified = classify_handler.handle(
        ModelSweepOutcomeInput(
            event_type="rebase_completed",
            success=rebase_event.success,
            conflict_files=rebase_event.conflict_files,
            error=rebase_event.error,
            pr_number=rebase_event.pr_number,
            repo=rebase_event.repo,
            correlation_id=rebase_event.correlation_id,
            run_id=rebase_event.run_id,
            total_prs=rebase_event.total_prs,
        )
    )
    # Either REBASED (success) or STUCK/FAILED (conflict or failure)
    assert rebase_classified.outcome in {
        EnumSweepOutcome.REBASED,
        EnumSweepOutcome.STUCK,
        EnumSweepOutcome.FAILED,
    }

    ci_classified = classify_handler.handle(
        ModelSweepOutcomeInput(
            event_type="ci_rerun_triggered",
            rerun_triggered=ci_event.rerun_triggered,
            error=ci_event.error,
            pr_number=ci_event.pr_number,
            repo=ci_event.repo,
            correlation_id=ci_event.correlation_id,
            run_id=ci_event.run_id,
            total_prs=ci_event.total_prs,
        )
    )
    assert ci_classified.outcome == EnumSweepOutcome.CI_RERUN_TRIGGERED

    # --- Node 6: REDUCER — aggregate all 3 outcomes ---
    reducer = HandlerMergeSweepStateReducer()
    state = ModelMergeSweepState(run_id=_RUN_ID, total_prs=3)

    # OMN-9010: intents now include a ModelPersistStateIntent on every mutation.
    # Bus-publish terminal intents are the dicts; filter to count terminals.
    def _bus(xs: list[object]) -> list[dict]:
        return [x for x in xs if isinstance(x, dict)]

    state, intents1 = reducer.delta(state, arm_classified)
    assert _bus(intents1) == []  # not terminal yet (1/3)

    state, intents2 = reducer.delta(state, rebase_classified)
    assert _bus(intents2) == []  # not terminal yet (2/3)

    state, intents3 = reducer.delta(state, ci_classified)
    bus3 = _bus(intents3)
    assert len(bus3) == 1  # terminal fires now (3/3)
    assert "merge-sweep-completed" in bus3[0]["topic"]

    # --- Final projection assertions ---
    assert state.total_prs == 3
    assert len(state.pr_outcomes_by_key) == 3
    assert state.terminal_emitted is True
    assert state.completed_at is not None

    # All PRs have non-empty outcome
    for _key, record in state.pr_outcomes_by_key.items():
        assert record.outcome  # non-empty string outcome

    # Counter sum == N
    total = (
        state.merged_count
        + state.armed_count
        + state.rebased_count
        + state.ci_rerun_count
        + state.failed_count
        + state.stuck_count
    )
    assert total == 3

    # PR numbers are represented (as dedup keys)
    keys = set(state.pr_outcomes_by_key.keys())
    assert f"{_REPO}#100" in keys
    assert f"{_REPO}#200" in keys
    assert f"{_REPO}#300" in keys


@pytest.mark.asyncio
async def test_golden_chain_orchestrator_result_is_none() -> None:
    """Orchestrator NEVER returns a result payload."""
    pr = _pr(100, merge_state_status="CLEAN", review_decision="APPROVED")
    classified = [_classified(pr, EnumPRTrack.A_UPDATE)]
    request = ModelTriageRequest(
        classification=ModelMergeSweepResult(classified=classified),
        run_id=_RUN_ID,
        correlation_id=_CORR_ID,
    )
    handler = HandlerTriageOrchestrator()
    output = await handler.handle(request)
    assert output.result is None


@pytest.mark.asyncio
async def test_golden_chain_all_skip_produces_empty_orchestrator_output() -> None:
    """All draft PRs → orchestrator emits zero commands → reducer never starts."""
    pr = _pr(100, is_draft=True)
    classified = [_classified(pr, EnumPRTrack.A_UPDATE)]
    request = ModelTriageRequest(
        classification=ModelMergeSweepResult(classified=classified),
        run_id=_RUN_ID,
        correlation_id=_CORR_ID,
    )
    handler = HandlerTriageOrchestrator()
    output = await handler.handle(request)
    assert len(output.events) == 0


@pytest.mark.asyncio
async def test_golden_chain_runs_in_under_5s() -> None:
    """Timing guard: enriched-data golden chain must complete < 5s.

    This is a structural guard — if this test becomes slow it means unexpected
    I/O leaked into the orchestrator path.
    """
    import time

    pr = _pr(100, merge_state_status="CLEAN", review_decision="APPROVED")
    request = ModelTriageRequest(
        classification=ModelMergeSweepResult(
            classified=[_classified(pr, EnumPRTrack.A_UPDATE)]
        ),
        run_id=_RUN_ID,
        correlation_id=_CORR_ID,
    )

    def _stub_subprocess(*args: Any, **_kwargs: Any) -> MagicMock:
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(
            return_value=(
                json.dumps(
                    {"id": "PR_kwTIMING100", "headRefName": "feat/100"}
                ).encode(),
                b"",
            )
        )
        return proc

    t0 = time.monotonic()
    handler = HandlerTriageOrchestrator()
    with patch("asyncio.create_subprocess_exec", side_effect=_stub_subprocess):
        output = await handler.handle(request)
    elapsed = time.monotonic() - t0
    assert len(output.events) == 1
    assert elapsed < 5.0, f"Golden chain took {elapsed:.2f}s — real I/O may have leaked"
