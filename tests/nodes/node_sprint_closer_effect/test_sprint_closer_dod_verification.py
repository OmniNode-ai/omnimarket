# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a verifier verdict for this ticket and invocation can authorize a sprint close."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelGithubGatewayRequest,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import criteria_revision
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources as sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    SprintCloserActivities,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_done_readback import TicketCall
from tests.nodes.node_ticket_closer_scheduled_effect import (
    test_gateway_open_prs as gateway,
)

pytestmark = pytest.mark.unit


def _exercise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: tuple[str, ...],
    owners: tuple[str, ...] = ("Owner",),
    *,
    running: bool = True,
    stamp: str = "2026-01-01T00:02:00Z",
    prs: gateway.FakeGateway | None = None,
    ticket_call: TicketCall | None = None,
    budget: int = 1200,
) -> tuple[ModelTicketOutcome, Mock, list[UUID]]:
    linear = Mock(spec=sources.LinearTicketNode)
    linear.read_issue.return_value = sources.LinearIssue(
        identifier="OMN-1",
        title="Trial",
        description="- [x] AC1: one",
        state="In Review",
        assignee=None,
    )
    runs: list[UUID] = []
    repo = "omnimarket"
    repo_slug = gateway.slug(repo)
    if len(replies) == 2:
        (tmp_path / repo).mkdir()

    def verify(
        args: list[str], *, cwd: Path, **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == (tmp_path / repo if runs else tmp_path)
        reply = replies[len(runs)]
        correlation = UUID(args[args.index("--correlation-id") + 1])
        runs.append(correlation)
        if reply == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        if reply == "malformed":
            return subprocess.CompletedProcess(args, 1, "bad state", "no contract")
        missing = reply in ("no_contract", "other_skip")
        failed = reply in ("failed", "failed_with_pass")
        status = "skipped" if missing else "failed" if failed else "verified"
        check = {
            "evidence_id": "contract" if missing else "check-1",
            "description": "Criterion one",
            "status": "verified" if reply == "failed_with_pass" else status,
            "binds_ac": ["AC1"],
        }
        state: dict[str, object] = {
            "ticket_id": "OMN-2" if reply == "foreign" else "OMN-1",
            "correlation_id": str(
                (runs[0] if len(runs) > 1 else uuid4())
                if reply == "stale"
                else correlation
            ),
            "started_at": "2026-01-01T00:00:00Z",
            "completed_at": "2026-01-01T00:01:00Z",
            "contract_repository": None if missing else repo_slug,
            "contract_source": None if missing else "product_repository",
            "contract_commit_sha": None if missing else "a" * 40,
            "contract_repo_path": None if missing else "contracts/OMN-1.yaml",
            "status": status,
            "checks": [] if reply == "empty" else [check],
            "error_message": "CONTRACT_MISSING: no contract"
            if reply == "no_contract"
            else None,
        }
        code = 1 if failed or missing or reply == "bad_exit" else 0
        if reply in ("native_missing", "contract_unavailable"):
            result = (
                EvidenceCollector._contract_missing_result(
                    "OMN-1", "No contract at the merge commit."
                )
                if reply == "native_missing"
                else EvidenceCollector._repo_contract_refusal(
                    "OMN-1", "Repository unavailable."
                )
            )
            state.update(
                status="failed",
                contract_repository=None,
                contract_source=None,
                contract_commit_sha=None,
                contract_repo_path=None,
                checks=[result.model_dump(mode="json")],
                error_message=f"EVIDENCE_CHECK_FAILED: contract: {result.message}",
                total_checks=1,
                failed_count=1,
            )
            code = 1
        if reply == "new_commit":
            state["contract_commit_sha"] = "b" * 40
        if reply == "new_path":
            state["contract_repo_path"] = "other/OMN-1.yaml"
        if reply == "new_source":
            state["contract_source"] = "unbound"
        if reply == "criteria_changed":
            state["criteria_revision"] = "c" * 64
        if reply == "wrong_owner":
            state["contract_repository"] = "elsewhere/omnimarket"
        if reply == "missing_revision":
            state["contract_commit_sha"] = None
        if reply == "verifier_error":
            state["error_message"] = "MISSING_PROOF"
        if reply == "checked":
            state["dry_run"] = True
            state["criteria_revision"] = criteria_revision("- [x] AC1: one")
        output = json.dumps(state, indent=2) + "\n"
        if reply in ("receipt", "two_states"):
            output += f"Receipt written to: {tmp_path}/OMN-1/dod_report.json\n"
        if reply == "two_states":
            output += json.dumps(state)
        return subprocess.CompletedProcess(args, code, output, "")

    monkeypatch.setattr(subprocess, "run", verify)
    publication = json.dumps(
        {
            "row": {
                "key": "omnimarket#1",
                "repository": "omnimarket",
                "number": 1,
                "title": "OMN-1: trial",
                "state": "running",
                "as_of": stamp,
            }
        }
    ).encode()
    gateway_reader = prs if prs is not None else gateway.FakeGateway()

    def read(request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        assert len(runs) == len(replies), "PR recheck must follow verification"
        return gateway_reader.read(request)

    monkeypatch.setattr(runtime_sprint_closer, "read_over_bus", read)
    monkeypatch.setattr(sources, "load_scope_overlay", gateway.scope)
    monkeypatch.setattr(sources, "_integration_max_age", lambda *_: 60)
    live = runtime_sprint_closer.live_sources(tmp_path)
    if ticket_call is not None:
        ticket_call.tracker.description = "- [x] AC1: one"
        linear = Mock(
            wraps=sources.LinearTicketNode(
                sources.BusTicketCall(call=ticket_call), tmp_path
            )
        )
    live.linear = linear
    live.clock = lambda: datetime(2026, 1, 1, 0, 3, tzinfo=UTC)
    live.integration_rows = (lambda: [publication]) if running else None
    live.pr_state = lambda: None
    plan = ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=owners,
        actor="test (none)",
        dry_run=False,
        activity_timeout_seconds=budget,
    )
    output = SprintCloserActivities(live).run_ticket(plan.model_dump_json(), "OMN-1")
    return ModelTicketOutcome.model_validate_json(output), linear, runs


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_owner",
        "missing_revision",
        "new_path",
        "criteria_changed",
        "verifier_error",
    ],
)
def test_consistent_but_unbound_verifier_result_cannot_authorize_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, (fault,))
    assert outcome.action is EnumCloserAction.NO_CHANGE
    assert outcome.missing
    linear.comment.assert_not_called()
    linear.set_done.assert_not_called()


def test_an_invalid_first_pass_cannot_be_replaced_by_a_clone_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, linear, runs = _exercise(tmp_path, monkeypatch, ("verifier_error", "ok"))
    assert len(runs) == 1
    assert outcome.action is EnumCloserAction.NO_CHANGE
    assert outcome.missing
    linear.comment.assert_not_called()
    linear.set_done.assert_not_called()


@pytest.mark.parametrize(
    "reading", ["clear", "opened", "truncated", "unread", "budget"]
)
def test_sprint_activity_rechecks_the_whole_scope_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reading: str
) -> None:
    repos = [gateway.slug(repo.name) for repo in gateway.scope().pr_repositories]
    last = repos[-1]
    prs = gateway.FakeGateway(
        {last: [gateway.fact(19, "OMN-1: more work", "follow-up")]}
        if reading == "opened"
        else {},
        truncated=frozenset({last}) if reading == "truncated" else frozenset(),
        failing=frozenset({last}) if reading == "unread" else frozenset(),
    )
    ticket_call = TicketCall()
    outcome, _, _ = _exercise(
        tmp_path,
        monkeypatch,
        ("checked", "checked"),
        prs=prs,
        ticket_call=ticket_call,
        budget=1 if reading == "budget" else 1200,
    )
    assert [request.repo for request in prs.requests] == (
        [] if reading == "budget" else repos
    )
    operations = [reply.operation.value for reply in ticket_call.replies]
    if reading == "clear":
        assert outcome.state_set == "Done"
        assert operations == ["read", "comment", "transition", "read"]
        assert ticket_call.tracker.transitions == 1
    else:
        assert outcome.action is EnumCloserAction.NO_CHANGE
        assert outcome.missing
        assert operations == ["read"]
        assert ticket_call.tracker.transitions == 0


@pytest.mark.parametrize("clone", [False, True])
@pytest.mark.parametrize(
    "fault",
    [
        "foreign",
        "stale",
        "failed_with_pass",
        "bad_exit",
        "empty",
        "malformed",
        "timeout",
        "other_skip",
        "two_states",
    ],
)
def test_bad_verifier_reading_never_uses_a_pass_or_seen_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clone: bool, fault: str
) -> None:
    replies = ("ok", fault) if clone else (fault,)
    outcome, linear, runs = _exercise(tmp_path, monkeypatch, replies)
    assert len(runs) == len(replies)
    assert outcome.action is EnumCloserAction.NO_CHANGE
    assert outcome.missing
    linear.comment.assert_not_called()
    linear.set_done.assert_not_called()


@pytest.mark.parametrize(
    "replies", [("ok", "ok"), ("no_contract",), ("receipt", "receipt")]
)
def test_matching_checks_and_explicitly_missing_contract_preserve_close_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replies: tuple[str, ...]
) -> None:
    outcome, linear, runs = _exercise(tmp_path, monkeypatch, replies)
    assert len(set(runs)) == len(replies)
    assert outcome.action is EnumCloserAction.SET_DONE
    linear.set_done.assert_called_once_with("OMN-1")


@pytest.mark.parametrize("reply", ["no_contract", "native_missing"])
def test_clone_cannot_erase_previously_found_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, ("ok", reply))
    assert outcome.action is EnumCloserAction.NO_CHANGE
    linear.set_done.assert_not_called()


def test_native_missing_contract_can_close_on_independent_running_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, ("native_missing",))
    assert outcome.action is EnumCloserAction.SET_DONE
    assert outcome.evidence == (
        "integration reading SEEN RUNNING: integration row omnimarket#1",
    )
    linear.set_done.assert_called_once_with("OMN-1")


@pytest.mark.parametrize(
    ("reply", "running"),
    [("native_missing", False), ("contract_unavailable", True), ("failed", True)],
)
def test_failed_verifier_cannot_close_without_both_absence_and_running_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str, running: bool
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, (reply,), running=running)
    assert outcome.action is not EnumCloserAction.SET_DONE
    assert outcome.missing
    linear.set_done.assert_not_called()


def test_actual_failed_check_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, ("ok", "failed"))
    assert outcome.action is EnumCloserAction.COMMENT_MISSING
    assert any("check-1 failed" in reason for reason in outcome.missing)
    linear.set_done.assert_not_called()


def test_unassigned_ticket_without_configured_owners_gets_evidence_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, ("ok",), owners=())
    assert outcome.action is EnumCloserAction.COMMENT_EVIDENCE
    linear.comment.assert_called_once()
    linear.set_done.assert_not_called()


@pytest.mark.parametrize(
    "change", ["new_commit", "new_path", "new_source", "criteria_changed"]
)
def test_clone_must_verify_the_same_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, ("ok", change))
    assert outcome.action is EnumCloserAction.NO_CHANGE
    assert "mismatch" in outcome.missing[0]
    linear.set_done.assert_not_called()


@pytest.mark.parametrize("stamp", ["2025-12-22T00:02:00Z", "2026-01-01T00:03:01Z"])
def test_running_evidence_outside_the_current_window_cannot_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stamp: str
) -> None:
    outcome, linear, _ = _exercise(tmp_path, monkeypatch, ("no_contract",), stamp=stamp)
    assert outcome.action is not EnumCloserAction.SET_DONE
    linear.set_done.assert_not_called()


def test_ticket_and_evidence_use_the_same_criterion_label() -> None:
    labels, ticked = sources.parse_criteria("- [x] AC01: proof")
    _, _, checks = sources.map_dod_checks(
        {"checks": [{"evidence_id": "one", "binds_ac": ["AC01"], "status": "verified"}]}
    )
    assert labels == ticked == checks[0].binds == ("AC1",)
