# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge touch and hostile report rows of the landing controller's recorded ticks 16464 to 16763 (OMN-27688).

The decisions log (decisions.jsonl) is not readable on the lab host that built this test, so each row is built from the
landing controller script at the cited line, one row per kind and outcome the inventory lists: ``judge_touch`` touched
(ticks 16467, 16475) and unreadable (16589, 16604), ``judge_friction`` written (16467, 16475) and failed (16654), and
``hostile_reviewer_escalated`` reported and failed (no row in the window; built from the hostile node handlers).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_landing_hostile_report_effect.handlers.handler_landing_hostile_report import (
    HandlerLandingHostileReport,
)
from omnimarket.nodes.node_landing_hostile_report_effect.models.model_landing_hostile_report import (
    ModelLandingHostileReportRequest,
)
from omnimarket.nodes.node_landing_hostile_review_compute.handlers.handler_landing_hostile_review import (
    HandlerLandingHostileReview,
)
from omnimarket.nodes.node_landing_hostile_review_compute.models.model_landing_hostile_review import (
    ModelLandingHostileReviewRequest,
)
from omnimarket.nodes.node_pr_landing_judge_touch_effect.handlers.handler_pr_landing_judge_touch import (
    HandlerPrLandingJudgeTouch,
)
from omnimarket.nodes.node_pr_landing_judge_touch_effect.models.model_judge_touch import (
    ModelJudgePath,
    ModelJudgeTouchObservation,
    ModelJudgeTouchRequest,
    ModelWorkerLease,
    ModelWorkerResult,
)

pytestmark = pytest.mark.unit

DISPATCH = "a" * 40
HEAD = "b" * 40
NOW = "2026-12-15T12:00:00Z"
PATHS = [ModelJudgePath(path=".github/workflows/ci.yml", kind="workflow")]


def _container(**port: object) -> Any:
    """A container whose every service is the one port built from ``port``."""
    service = SimpleNamespace(**port)
    return SimpleNamespace(get_service=lambda _key: service)


def _request(
    *, pr: str = "omnimarket#7917", prior: dict | None = None
) -> ModelJudgeTouchRequest:
    return ModelJudgeTouchRequest(
        leases=[ModelWorkerLease(lease_id=41, pr=pr, dispatch_head=DISPATCH)],
        results=[ModelWorkerResult(lease_id=41, head_sha=HEAD)],
        prior_touches=prior or {},
        live_state={pr: "OPEN"},
        live_base={pr: "dev"},
        default_branches={"omnimarket": "dev"},
        landing_branch="dev",
        now=NOW,
    )


def _handler(
    observation: ModelJudgeTouchObservation,
    appended: list[str],
    *,
    ledger_ok: bool = True,
) -> HandlerPrLandingJudgeTouch:
    def read(
        repo: str, dispatch: str, head: str, base: str, number: str
    ) -> ModelJudgeTouchObservation:
        assert (repo, dispatch, head, base, number) == (
            "omnimarket",
            DISPATCH,
            HEAD,
            "dev",
            "7917",
        )
        return observation

    def append(row: str) -> tuple[bool, str]:
        appended.append(row)
        return (True, "") if ledger_ok else (False, "ledger refused")

    return HandlerPrLandingJudgeTouch(
        _container(read_judge_touch=read, ledger_append=append)
    )


@pytest.mark.parametrize("tick", [16467, 16475])
def test_judge_touch_touched_then_judge_friction_written(tick: int) -> None:
    appended: list[str] = []
    result = _handler(
        ModelJudgeTouchObservation(status="touched", paths=PATHS), appended
    ).handle(_request())
    touch, friction = result.events
    assert (
        touch.kind,
        touch.outcome,
        touch.subject,
        touch.head_sha,
        touch.lease_id,
    ) == ("judge_touch", "touched", "omnimarket#7917", HEAD, 41)
    assert touch.detail == ".github/workflows/ci.yml (workflow)"
    assert (friction.kind, friction.outcome, friction.subject) == (
        "judge_friction",
        "written",
        "omnimarket#7917",
    )
    assert friction.detail == ""
    assert result.touches["omnimarket#7917"].friction is True
    (row,) = appended
    assert row.startswith(
        f"{NOW} | FRICTION | lane=landing-controller | ticket=OMN-20768 | actor=script:landing-controller"
    )
    assert "class=worker-touched-judge" in row
    assert f"head={HEAD}" in row
    assert "lease=L41" in row
    assert "observation only, landing continues under normal CI rules" in row


@pytest.mark.parametrize("tick", [16589, 16604])
def test_judge_touch_unreadable_is_recorded_not_dropped(tick: int) -> None:
    appended: list[str] = []
    obs = ModelJudgeTouchObservation(
        status="unreadable",
        paths=[ModelJudgePath(path="(unreadable diff)", kind="unreadable")],
        detail="no clone at /x",
    )
    result = _handler(obs, appended).handle(_request())
    touch, friction = result.events
    assert (touch.kind, touch.outcome, touch.read_error) == (
        "judge_touch",
        "unreadable",
        "no clone at /x",
    )
    assert (friction.kind, friction.outcome) == ("judge_friction", "written")
    assert "unreadable because no clone at /x" in appended[0]


def test_judge_touch_judge_friction_failed_keeps_the_note_for_the_next_tick() -> (
    None
):  # tick 16654
    appended: list[str] = []
    result = _handler(
        ModelJudgeTouchObservation(status="touched", paths=PATHS),
        appended,
        ledger_ok=False,
    ).handle(_request())
    friction = result.events[1]
    assert (friction.kind, friction.outcome, friction.detail) == (
        "judge_friction",
        "failed",
        "ledger refused",
    )
    assert result.touches["omnimarket#7917"].friction is False
    retry: list[str] = []
    again = _handler(
        ModelJudgeTouchObservation(status="touched", paths=PATHS), retry
    ).handle(
        _request(
            prior={k: v.model_dump() for k, v in result.touches.items()}
        ).model_copy(update={"results": []})
    )
    assert [e.outcome for e in again.events] == ["written"]
    assert len(retry) == 1


def test_judge_touch_clean_and_unchanged_head_record_nothing() -> None:
    appended: list[str] = []
    assert (
        _handler(ModelJudgeTouchObservation(status="clean"), appended)
        .handle(_request())
        .events
        == []
    )
    same = _request().model_copy(
        update={
            "leases": [
                ModelWorkerLease(lease_id=41, pr="omnimarket#7917", dispatch_head=HEAD)
            ]
        }
    )
    assert (
        _handler(ModelJudgeTouchObservation(status="clean"), appended)
        .handle(same)
        .events
        == []
    )
    assert appended == []


def test_judge_touch_closed_pr_drops_once_its_note_was_written() -> None:
    appended: list[str] = []
    prior = {
        "omnimarket#7917": {
            "head": HEAD,
            "dispatch_head": DISPATCH,
            "lease_id": 41,
            "paths": [],
            "status": "touched",
            "detail": "",
            "at": NOW,
            "friction": True,
            "disarm_event": False,
        }
    }
    req = _request(prior=prior).model_copy(
        update={
            "leases": [],
            "results": [],
            "live_state": {"omnimarket#7917": "MERGED"},
        }
    )
    assert (
        _handler(ModelJudgeTouchObservation(status="clean"), appended)
        .handle(req)
        .touches
        == {}
    )


def _hostile_request(
    memory: dict, in_flight: int = 2
) -> ModelLandingHostileReportRequest:
    return ModelLandingHostileReportRequest(
        hostile_now={
            "omnimarket#7917": {
                "head_sha": HEAD,
                "verdict": "degraded_quorum",
                "report": True,
            }
        },
        memory=memory,
        in_flight=in_flight,
        slots=3,
        node_keys={"omnimarket#7917": "OmniNode-ai/omnimarket#7917"},
        home_dir=Path("/omni"),
        state_dir=Path("/state"),
    )


@pytest.mark.parametrize(
    ("ok", "outcome", "mark"), [(True, "reported", HEAD), (False, "failed", None)]
)
def test_hostile_report_judge_row_once_per_head(
    ok: bool, outcome: str, mark: str | None
) -> None:
    rows: list[str] = []
    merged: list[dict] = []
    handler = HandlerLandingHostileReport(
        _container(
            ledger_append=lambda row: (rows.append(row) or ok, "" if ok else "refused"),
            stamp=lambda: NOW,
            orchestrator_lane=lambda: "orchestrator-x",
            sidecar_merge=merged.append,
        )
    )
    memory = {"omnimarket#7917": {"job": "9", "since": NOW, "reported_head": None}}
    result = handler.handle(_hostile_request(memory))
    (row,) = result.rows
    assert (row["kind"], row["subject"], row["outcome"], row["head_sha"]) == (
        "hostile_reviewer_escalated",
        "omnimarket#7917",
        outcome,
        HEAD,
    )
    assert result.memory["omnimarket#7917"]["reported_head"] == mark
    assert "to=orchestrator-x" in rows[0]
    assert "ticket=OMN-20910" in rows[0]
    assert "OmniNode-ai/omnimarket#7917" in rows[0]
    assert bool(merged) is (not ok)


def test_hostile_review_escalates_a_spent_head_once() -> None:
    review = HandlerLandingHostileReview().handle(
        ModelLandingHostileReviewRequest(
            verdict="degraded_quorum",
            job="9",
            head=HEAD,
            now=NOW,
            slot_free=False,
            stale={"heads": {HEAD: ["rerun_reviewer"] * 3}, "at": NOW},
            memory={},
        )
    )
    assert (review.step, review.report) == ("escalate", True)
    assert review.gate == f"hostile_reviewer_unavailable:degraded_quorum@{HEAD[:12]}"
    again = HandlerLandingHostileReview().handle(
        ModelLandingHostileReviewRequest(
            verdict="degraded_quorum",
            job="9",
            head=HEAD,
            now=NOW,
            slot_free=False,
            stale={"heads": {HEAD: ["rerun_reviewer"] * 3}, "at": NOW},
            memory=review.memory,
        )
    )
    assert again.report is False


def test_hostile_verdict_judge_reads_a_job_log_once() -> None:
    from omnimarket.nodes.node_landing_hostile_verdict_effect.handlers.handler_landing_hostile_verdict import (
        HandlerLandingHostileVerdict,
    )
    from omnimarket.nodes.node_landing_hostile_verdict_effect.models.model_landing_hostile_verdict import (
        ModelLandingHostileVerdictRequest,
    )

    reads: list[tuple[str, str]] = []

    def tail(short: str, job: str) -> str | None:
        reads.append((short, job))
        return "VERDICT blocked"

    handler = HandlerLandingHostileVerdict(
        _container(
            job_log_tail=tail,
            verdict_of=lambda text: "blocked" if text and "blocked" in text else None,
        )
    )
    first = handler.handle(
        ModelLandingHostileVerdictRequest(short="omnimarket#7917", job="9", now=NOW)
    )
    assert (first.verdict, first.log_read, first.memory) == (
        "blocked",
        True,
        {"job": "9", "verdict": "blocked", "at": NOW},
    )
    again = handler.handle(
        ModelLandingHostileVerdictRequest(
            short="omnimarket#7917",
            job="9",
            now=NOW,
            memory={"omnimarket#7917": first.memory or {}},
        )
    )
    assert (again.verdict, again.log_read) == ("blocked", False)
    assert reads == [("omnimarket#7917", "9")]
    assert (
        handler.handle(
            ModelLandingHostileVerdictRequest(
                short="omnimarket#7917", job=None, now=NOW
            )
        ).verdict
        is None
    )
