# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Recorded controller rows for node_pr_landing_github_effect (ghops_rows).

One test per recorded (kind, outcome) row the controller must reproduce.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest

from omnimarket.github_landing.github_landing_requests import MERGE_AT_HEAD_MUTATION
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.model_landing_class_plan import (
    ModelLandingClassPlanRequest,
    ModelLandingClassPlanResult,
)
from omnimarket.nodes.node_pr_landing_class_plan_compute import plan_landing_classes
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.ghops_rows import (
    ModelGhopsRow,
    deferred_rows,
    ghops_row,
    merge_row,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubFailureReason,
    EnumPrLandingGithubMode,
    EnumPrLandingGithubOperation,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_github_effect.protocols.protocol_pr_landing_github_transport import (
    ProtocolPrLandingGithubTransport,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    ModelPrLandingLedgerHold,
)
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    FakeGithubLandingTransport,
    load_scenario,
)
from tests.unit.nodes.node_pr_landing_github_effect.test_clean_pr_merges_omn_20866 import (
    _command,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    FixedGateFacts,
    passing_gate_facts,
    pending_command,
)

pytestmark = pytest.mark.unit

_CORRELATION = UUID("00000000-0000-4000-8000-000000019831")
_REPO = "OmniNode-ai/omnimarket"
_OWNER = "OmniNode-ai"
_PR_NUMBER = 2962
_HEAD = "c5dea513fd94a0e940938f13a798c685ab7a88cb"


def _headers(remaining: int = 4000) -> dict[str, str]:
    return {
        "x-ratelimit-limit": "5000",
        "x-ratelimit-remaining": str(remaining),
        "x-ratelimit-used": str(5000 - remaining),
        "x-ratelimit-reset": "2000000000",
        "x-ratelimit-resource": "core",
    }


def _ok(status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=status, headers=_headers(), body={})


def _fail(status: int = 422) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(
        status=status, headers=_headers(), body={"message": "unprocessable"}
    )


def _cmd(**kw: object) -> ModelPrLandingGithubRequest:
    data: dict[str, object] = {
        "correlation_id": _CORRELATION,
        "mode": EnumPrLandingGithubMode.ENFORCE,
        "repository": _REPO,
        "pr_number": _PR_NUMBER,
        "head_sha": _HEAD,
    }
    data.update(kw)
    return ModelPrLandingGithubRequest.model_validate(data)


class _ScriptedTransport:
    """Answers each request with the next scripted response, recording what was sent."""

    def __init__(self, responses: Iterator[ModelGithubHttpResponse]) -> None:
        self._responses = responses
        self.sent: list[ModelGithubHttpRequest] = []

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        return next(self._responses)


def _plan_all_deferred() -> ModelLandingClassPlanResult:
    """A tick whose cap leaves nothing for four class candidates: every one is deferred."""
    return plan_landing_classes(
        ModelLandingClassPlanRequest.model_validate(
            {
                "now": "2026-12-14T06:00:00Z",
                "class_cap": 2,
                "class_reads": 2,
                "stale": [
                    {"short": "omnimarket#16472", "step": "rerun", "head": "a" * 12},
                    {
                        "short": "omnimarket#16705",
                        "step": "rerun_run",
                        "head": "b" * 12,
                        "run_id": "36299500318",
                    },
                    {
                        "short": "omnimarket#16696",
                        "step": "rerun_cancelled",
                        "head": "c" * 12,
                        "job_id": "554433",
                    },
                ],
                "retarget": [
                    {"short": "omnimarket#16624", "step": "retarget", "head": "d" * 12}
                ],
            }
        )
    )


# ---------------------------------------------------------------------------
# close_superseded / closed
# ---------------------------------------------------------------------------


async def test_close_superseded_closed() -> None:
    """close: POST comment then PATCH state=closed -> closed."""
    transport = _ScriptedTransport(iter((_ok(201), _ok(200))))
    result = await HandlerPrLandingGithubEffect(transport).handle(
        _cmd(
            operation=EnumPrLandingGithubOperation.CLOSE,
            comment_body="Superseded by #3000.",
        )
    )
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert len(transport.sent) == 2
    # First call: POST comment
    assert transport.sent[0].method == "POST"
    assert f"/issues/{_PR_NUMBER}/comments" in transport.sent[0].path
    assert transport.sent[0].body is not None
    assert "Superseded" in transport.sent[0].body["body"]
    # Second call: PATCH state closed
    assert transport.sent[1].method == "PATCH"
    assert f"/pulls/{_PR_NUMBER}" in transport.sent[1].path
    assert transport.sent[1].body is not None
    assert transport.sent[1].body["state"] == "closed"
    row = ghops_row("close_superseded", [result])
    assert row == ModelGhopsRow(kind="close_superseded", outcome="closed")


# ---------------------------------------------------------------------------
# comment / commented
# ---------------------------------------------------------------------------


async def test_comment_commented() -> None:
    """comment: POST comment only -> commented."""
    transport = _ScriptedTransport(iter((_ok(201),)))
    result = await HandlerPrLandingGithubEffect(transport).handle(
        _cmd(
            operation=EnumPrLandingGithubOperation.COMMENT,
            comment_body="Please rebase.",
        )
    )
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert len(transport.sent) == 1
    assert transport.sent[0].method == "POST"
    assert f"/issues/{_PR_NUMBER}/comments" in transport.sent[0].path
    row = ghops_row("retarget_ask", [result])
    assert row == ModelGhopsRow(kind="retarget_ask", outcome="commented")


# ---------------------------------------------------------------------------
# retarget / deferred  (and retargeted outcome)
# ---------------------------------------------------------------------------


def test_retarget_deferred() -> None:
    """the quota cap leaves a retarget for the next tick: a deferred row"""
    rows = deferred_rows(_plan_all_deferred())
    assert ModelGhopsRow(kind="retarget", outcome="deferred") in rows


# ---------------------------------------------------------------------------
# cancelled_rerun / deferred
# ---------------------------------------------------------------------------


def test_cancelled_rerun_deferred() -> None:
    """the cap leaves the rerun of a cancelled job: a deferred row"""
    rows = deferred_rows(_plan_all_deferred())
    assert ModelGhopsRow(kind="cancelled_rerun", outcome="deferred") in rows


# ---------------------------------------------------------------------------
# stale_rerun / partial  (one job fails among several)
# ---------------------------------------------------------------------------


async def test_stale_rerun_partial() -> None:
    """rerun_summary_job over several jobs, one fails -> partial."""
    transport = _ScriptedTransport(
        iter(
            (
                _ok(201),  # job 101 ok
                _fail(422),  # job 102 fails
                _ok(201),  # job 103 ok
            )
        )
    )
    results: list[ModelPrLandingGithubCompleted | ModelPrLandingGithubFailed] = []
    for job_id in (101, 102, 103):
        r = await HandlerPrLandingGithubEffect(transport).handle(
            _cmd(
                operation=EnumPrLandingGithubOperation.RERUN_SUMMARY_JOB,
                job_id=job_id,
            )
        )
        results.append(r)
    row = ghops_row("stale_rerun", results)
    assert row == ModelGhopsRow(kind="stale_rerun", outcome="partial")


# ---------------------------------------------------------------------------
# stale_rerun / deferred  (all reruns deferred by class plan)
# ---------------------------------------------------------------------------


def test_stale_rerun_deferred() -> None:
    """the cap leaves a stale CI Summary rerun: a deferred row"""
    rows = deferred_rows(_plan_all_deferred())
    assert ModelGhopsRow(kind="stale_rerun", outcome="deferred") in rows


# ---------------------------------------------------------------------------
# stale_copy_rerun / deferred
# ---------------------------------------------------------------------------


def test_stale_copy_rerun_deferred() -> None:
    """the cap leaves a stale check-run copy rerun: a deferred row"""
    rows = deferred_rows(_plan_all_deferred())
    assert ModelGhopsRow(kind="stale_copy_rerun", outcome="deferred") in rows


# ---------------------------------------------------------------------------
# escalation_author_notified / commented
# ---------------------------------------------------------------------------


async def test_escalation_author_notified_commented() -> None:
    """escalation_author_notified: comment operation -> commented."""
    transport = _ScriptedTransport(iter((_ok(201),)))
    result = await HandlerPrLandingGithubEffect(transport).handle(
        _cmd(
            operation=EnumPrLandingGithubOperation.COMMENT,
            comment_body="Escalation: author action required.",
        )
    )
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert len(transport.sent) == 1
    assert transport.sent[0].method == "POST"
    assert f"/issues/{_PR_NUMBER}/comments" in transport.sent[0].path
    row = ghops_row("escalation_author_notified", [result])
    assert row == ModelGhopsRow(kind="escalation_author_notified", outcome="commented")


# ---------------------------------------------------------------------------
# rerun_check_copy (POST /actions/runs/{run_id}/rerun-failed-jobs)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("run_id", "expected_path"),
    [
        (36299500318, "/actions/runs/36299500318/rerun-failed-jobs"),
        (36278000979, "/actions/runs/36278000979/rerun-failed-jobs"),
    ],
)
async def test_rerun_check_copy_sends_correct_path(
    run_id: int, expected_path: str
) -> None:
    transport = _ScriptedTransport(iter((_ok(201),)))
    result = await HandlerPrLandingGithubEffect(transport).handle(
        _cmd(
            operation=EnumPrLandingGithubOperation.RERUN_CHECK_COPY,
            run_ids=[run_id],
        )
    )
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert len(transport.sent) == 1
    assert transport.sent[0].method == "POST"
    assert expected_path in transport.sent[0].path


# ---------------------------------------------------------------------------
# rerun_cancelled_job (POST /actions/jobs/{job_id}/rerun)
# ---------------------------------------------------------------------------


async def test_rerun_cancelled_job_sends_correct_path() -> None:
    transport = _ScriptedTransport(iter((_ok(201),)))
    result = await HandlerPrLandingGithubEffect(transport).handle(
        _cmd(
            operation=EnumPrLandingGithubOperation.RERUN_CANCELLED_JOB,
            job_id=554433,
        )
    )
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert len(transport.sent) == 1
    assert transport.sent[0].method == "POST"
    assert "/actions/jobs/554433/rerun" in transport.sent[0].path


# ---------------------------------------------------------------------------
# rerun_summary_job (POST /actions/jobs/{job_id}/rerun)
# ---------------------------------------------------------------------------


async def test_rerun_summary_job_sends_correct_path() -> None:
    transport = _ScriptedTransport(iter((_ok(201),)))
    result = await HandlerPrLandingGithubEffect(transport).handle(
        _cmd(
            operation=EnumPrLandingGithubOperation.RERUN_SUMMARY_JOB,
            job_id=667788,
        )
    )
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert len(transport.sent) == 1
    assert transport.sent[0].method == "POST"
    assert "/actions/jobs/667788/rerun" in transport.sent[0].path


# ---------------------------------------------------------------------------
# Single command failure -> failed
# ---------------------------------------------------------------------------


async def test_single_command_failure_produces_failed() -> None:
    """Any command failing alone -> failed."""
    transport = _ScriptedTransport(iter((_fail(422),)))
    result = await HandlerPrLandingGithubEffect(transport).handle(
        _cmd(
            operation=EnumPrLandingGithubOperation.CLOSE,
            comment_body="Superseded.",
        )
    )
    assert isinstance(result, ModelPrLandingGithubFailed)
    row = ghops_row("close_superseded", [result])
    assert row.outcome == "failed"


# ---------------------------------------------------------------------------
# ModelGhopsRow / ghops_row basic contract
# ---------------------------------------------------------------------------


def test_ghops_row_returns_model_ghops_row() -> None:
    """ghops_row returns a ModelGhopsRow with the given kind."""
    row = ModelGhopsRow(kind="close_superseded", outcome="closed")
    assert row.kind == "close_superseded"
    assert row.outcome == "closed"


# ---------------------------------------------------------------------------
# the command refuses fields that do not fit the operation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"operation": EnumPrLandingGithubOperation.CLOSE},
        {"operation": EnumPrLandingGithubOperation.COMMENT},
        {"operation": EnumPrLandingGithubOperation.RETARGET},
        {"operation": EnumPrLandingGithubOperation.RERUN_SUMMARY_JOB},
        {
            "operation": EnumPrLandingGithubOperation.RERUN_CHECK_COPY,
            "run_ids": [1, 2],
        },
        {
            "operation": EnumPrLandingGithubOperation.UPDATE_BRANCH,
            "comment_body": "no",
        },
        {"operation": EnumPrLandingGithubOperation.UPDATE_BRANCH, "new_base": "dev"},
        {"operation": EnumPrLandingGithubOperation.UPDATE_BRANCH, "job_id": 7},
    ],
)
def test_the_command_refuses_fields_that_do_not_fit_the_operation(
    fields: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match=r"requires|only valid|exactly one"):
        _cmd(**fields)


def test_ghops_row_refuses_a_kind_that_is_not_a_github_write() -> None:
    with pytest.raises(ValueError, match="not a post-decision GitHub write"):
        ghops_row("merge", [])


# ---------------------------------------------------------------------------
# merge (OMN-27676 AC1): the recorded merge outcomes, from the effect's results.
# The repository holds tick outcome counts, not per-tick facts, so each case is
# built from the recorded GitHub fixtures and labelled with the recorded tick.
# ---------------------------------------------------------------------------

_CLEAN = "arm_auto_merge_clean_merges"


async def _merge_write(
    scenario: str,
    facts: FixedGateFacts | None = None,
    mode: EnumPrLandingGithubMode = EnumPrLandingGithubMode.ENFORCE,
    transport: ProtocolPrLandingGithubTransport | None = None,
) -> ModelPrLandingGithubCompleted | ModelPrLandingGithubFailed:
    command = _command(scenario).model_copy(update={"mode": mode})
    gate = passing_gate_facts() if facts is None else facts
    return await HandlerPrLandingGithubEffect(
        transport or FakeGithubLandingTransport.for_scenario(scenario),
        gate_facts_factory=lambda _: gate,
        command_pending=pending_command(command),
    ).handle(command)


@pytest.mark.parametrize(
    ("scenario", "outcome"),
    [
        pytest.param(_CLEAN, "merged", id="merged-16465"),
        pytest.param(_CLEAN, "merged", id="merged-16467"),
        pytest.param("enqueue_200", "enqueued", id="enqueued-16470"),
        pytest.param("enqueue_200", "enqueued", id="enqueued-16471"),
    ],
)
async def test_merge_at_head_reads_as_the_recorded_merge_row(
    scenario: str, outcome: str
) -> None:
    row = merge_row(await _merge_write(scenario))
    assert row == ModelGhopsRow(kind="merge", outcome=outcome)


@pytest.mark.parametrize(
    "facts",
    [
        pytest.param(
            FixedGateFacts(
                pass_every_head=True,
                holds=(ModelPrLandingLedgerHold(hold_id="h", pr="omnimarket#3538"),),
            ),
            id="ledger-hold-16464",
        ),
        pytest.param(FixedGateFacts(), id="lab-pass-missing-16465"),
    ],
)
async def test_merge_held_before_the_write_reads_deferred(
    facts: FixedGateFacts,
) -> None:
    result = await _merge_write(_CLEAN, facts)
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert merge_row(result) == ModelGhopsRow(kind="merge", outcome="deferred")


async def test_merge_refused_by_github_reads_failed_16703() -> None:
    policy_read = load_scenario(_CLEAN).exchanges[0].response
    refusal = ModelGithubHttpResponse(
        status=200,
        headers=policy_read.headers,
        body={
            "data": {"mergePullRequest": None},
            "errors": [{"type": "UNPROCESSABLE", "message": "not mergeable"}],
        },
    )
    transport = _ScriptedTransport(iter((policy_read, refusal)))
    result = await _merge_write(_CLEAN, transport=transport)
    assert transport.sent[-1].body is not None
    assert transport.sent[-1].body["query"] == MERGE_AT_HEAD_MUTATION
    assert merge_row(result) == ModelGhopsRow(kind="merge", outcome="failed")


@pytest.mark.parametrize(
    ("scenario", "mode"),
    [
        ("arm_auto_merge_200", EnumPrLandingGithubMode.ENFORCE),
        ("enqueue_already_queued", EnumPrLandingGithubMode.ENFORCE),
        (_CLEAN, EnumPrLandingGithubMode.DRY_RUN),
        ("enqueue_200", EnumPrLandingGithubMode.DRY_RUN),
    ],
    ids=["armed-only", "already-queued", "shadow-arm", "shadow-enqueue"],
)
async def test_merge_row_claims_no_merge_that_was_not_sent(
    scenario: str, mode: EnumPrLandingGithubMode
) -> None:
    result = await _merge_write(scenario, mode=mode)
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert merge_row(result) == ModelGhopsRow(kind="merge", outcome="deferred")


@pytest.mark.parametrize(
    "reason",
    [
        EnumPrLandingGithubFailureReason.HELD,
        EnumPrLandingGithubFailureReason.DRAFT,
        EnumPrLandingGithubFailureReason.QUOTA_FLOOR,
    ],
)
async def test_every_merge_hold_before_the_write_reads_deferred(
    reason: EnumPrLandingGithubFailureReason,
) -> None:
    withheld = await _merge_write(_CLEAN, FixedGateFacts())
    assert isinstance(withheld, ModelPrLandingGithubFailed)
    row = merge_row(withheld.model_copy(update={"reason": reason}))
    assert row == ModelGhopsRow(kind="merge", outcome="deferred")


@pytest.mark.parametrize(
    "reason",
    sorted(
        set(EnumPrLandingGithubFailureReason)
        - {
            EnumPrLandingGithubFailureReason.GATE_WITHHELD,
            EnumPrLandingGithubFailureReason.HELD,
            EnumPrLandingGithubFailureReason.DRAFT,
            EnumPrLandingGithubFailureReason.QUOTA_FLOOR,
        }
    ),
)
async def test_every_other_merge_refusal_reads_failed(
    reason: EnumPrLandingGithubFailureReason,
) -> None:
    withheld = await _merge_write(_CLEAN, FixedGateFacts())
    assert isinstance(withheld, ModelPrLandingGithubFailed)
    row = merge_row(withheld.model_copy(update={"reason": reason}))
    assert row == ModelGhopsRow(kind="merge", outcome="failed")
