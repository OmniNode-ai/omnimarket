# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex scm <verb>`` against a fake bus and a fixture watcher state (OMN-20913, AC1).

The fake bus stands where the runtime does: a command published on a node's
contract command topic is validated as that node's input model and answered
with that node's output model on the contract's terminal topic, at a known
partition and offset. Local-first reads are checked to publish nothing when
the watcher state answers.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest
from click.testing import CliRunner, Result
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from omnibase_infra.errors import InfraConnectionError
from pydantic import BaseModel, ConfigDict, SecretStr, create_model

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    GithubCredential,
)
from omnimarket.handlers.scm import scm_cli
from omnimarket.handlers.scm.handler_scm_dispatch import (
    SCM_REFUSED_VERBS,
    SCM_VERBS,
    contract_operations,
    load_topics,
)
from omnimarket.models.pr_claim import EnumPrClaimOperation, ModelPrClaimRegistryRequest
from omnimarket.models.scm import EnumScmNode
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_gateway_io import (
    ModelGithubGatewayRequest,
    ModelGithubGatewayResponse,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_pr_claim_lookup import (
    carried_claim_refusal,
)
from omnimarket.nodes.node_github_repo_write_effect.models.model_repo_write_io import (
    EnumRepoWriteMode,
    EnumRepoWriteOperation,
    EnumRepoWriteRefusal,
    ModelRepoWriteCompleted,
    ModelRepoWriteFailed,
    ModelRepoWriteRequest,
)
from tests.nodes.node_github_repo_gateway_effect.recorded_transport import (
    JsonExchange,
    RecordedGatewayTransport,
    get,
    json_response,
    run_job,
)

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
HEAD = "a" * 40
NODE_ID = "PR_kwDOAbCdEf4AAAABcDeFgH"
MOVED = "b" * 40
GATEWAY = load_topics(EnumScmNode.GATEWAY)
WRITE = load_topics(EnumScmNode.WRITE)


@dataclass
class _Message:
    value: bytes
    partition: int
    offset: str


_Callback = Callable[[_Message], Awaitable[None]]


class FakeBus:
    """The runtime's side of the two source-control nodes, in memory."""

    def __init__(self, *, fail_writes: bool = False, answer: bool = True) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.groups: set[str] = set()
        self._subscribers: dict[str, list[_Callback]] = {}
        self._offset = 41
        self._fail_writes = fail_writes
        self._answer = answer

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        envelope = json.loads(value)
        self.published.append((topic, envelope))
        if not self._answer:
            return
        terminal_topic, payload = self._respond(topic, envelope["payload"])
        self._offset += 1
        reply = ModelEventEnvelope[dict[str, object]](
            payload=payload,
            correlation_id=envelope["correlation_id"],
            parent_envelope_id=envelope["envelope_id"],
            event_type="omnimarket.terminal",
        )
        message = _Message(
            value=json.dumps(reply.model_dump(mode="json")).encode(),
            partition=0,
            offset=str(self._offset),
        )
        for callback in list(self._subscribers.get(terminal_topic, [])):
            await callback(message)

    async def subscribe(
        self,
        topic: str,
        node_identity: Any = None,
        on_message: _Callback | None = None,
        *,
        group_id: str | None = None,
    ) -> Callable[[], Awaitable[None]]:
        assert on_message is not None
        if group_id is not None:
            self.groups.add(group_id)
        self._subscribers.setdefault(topic, []).append(on_message)

        async def unsubscribe() -> None:
            self._subscribers[topic].remove(on_message)

        return unsubscribe

    async def subscribe_ungrouped(
        self, topic: str, on_message: _Callback
    ) -> Callable[[], Awaitable[None]]:
        return await self.subscribe(topic, on_message=on_message)

    def _respond(
        self, topic: str, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        if topic == GATEWAY.command:
            request = ModelGithubGatewayRequest.model_validate(payload)
            response = ModelGithubGatewayResponse.model_validate(
                {
                    "correlation_id": str(request.correlation_id),
                    "result": _GATEWAY_RESULTS[request.operation.value](request),
                }
            )
            return GATEWAY.success, response.model_dump(mode="json")
        assert topic == WRITE.command, topic
        write = ModelRepoWriteRequest.model_validate(payload)
        common = {
            "correlation_id": write.correlation_id,
            "operation": write.operation,
            "repo": write.repo,
            "mode": EnumRepoWriteMode.ENFORCE,
            "idempotency_key": write.idempotency_key,
            "requested_by_lane": write.requested_by_lane,
            "pr_number": write.pr_number or 77,
        }
        if self._fail_writes:
            failed = ModelRepoWriteFailed(
                **common,
                reason=EnumRepoWriteRefusal.HEAD_MOVED,
                detail="head moved",
            )
            assert WRITE.failure is not None
            return WRITE.failure, failed.model_dump(mode="json")
        completed = ModelRepoWriteCompleted(
            **common, html_url=f"https://github.com/{write.repo}/pull/77", head_sha=HEAD
        )
        return WRITE.success, completed.model_dump(mode="json")


def _pr(request: ModelGithubGatewayRequest) -> dict[str, Any]:
    return {"repo": request.repo, "pr_number": request.pr_number}


_GATEWAY_RESULTS: dict[str, Callable[[ModelGithubGatewayRequest], dict[str, Any]]] = {
    "open_pr_facts": lambda r: {
        "operation": "open_pr_facts",
        "repo": r.repo,
        "total_count": 0,
        "truncated": False,
        "prs": [],
    },
    "pr_text": lambda r: {
        "operation": "pr_text",
        **_pr(r),
        "title": "t",
        "body": "b",
        "body_truncated": False,
        "state": "open",
        "is_draft": True,
        "merged": False,
        "author": "a",
        "head_ref": "omn-20913-scratch-1",
        "head_sha": HEAD,
        "base_ref": "dev",
        "truncated": False,
    },
    "pr_status": lambda r: {
        "operation": "pr_status",
        **_pr(r),
        "overall": "green",
        "blocked": False,
        "merge_state_status": "CLEAN",
    },
    "ci_checks": lambda r: {
        "operation": "ci_checks",
        **_pr(r),
        "overall": "green",
        "total": 1,
        "passed": 1,
        "failed": 0,
        "pending": 0,
    },
    "open_prs_list": lambda r: {
        "operation": "open_prs_list",
        "repo": r.repo,
        "count": 0,
    },
    "merge_commit_sha": lambda r: {
        "operation": "merge_commit_sha",
        **_pr(r),
        "merged": False,
    },
    "review_gate": lambda r: {
        "operation": "review_gate",
        **_pr(r),
        "unresolved_threads": 0,
        "blocked": False,
    },
    "ticket_ref": lambda r: {
        "operation": "ticket_ref",
        **_pr(r),
        "head_ref": "jonah/omn-20913-x",
        "ticket_id": "OMN-20913",
    },
    "branch_protection": lambda r: {"operation": "branch_protection", "repo": r.repo},
    "workflow_runs": lambda r: {
        "operation": "workflow_runs",
        "repo": r.repo,
        "truncated": False,
    },
    "run_jobs": lambda r: {
        "operation": "run_jobs",
        "repo": r.repo,
        "run_id": r.run_id,
        "truncated": False,
    },
    "job_log_tail": lambda r: {
        "operation": "job_log_tail",
        "repo": r.repo,
        "job_id": r.job_id,
        "total_bytes": 4,
        "truncated": False,
        "text": "done",
    },
    "job_log_fill": lambda r: {
        "operation": "job_log_fill",
        "repo": r.repo,
        "job_id": r.job_id,
        "total_bytes": 4,
        "truncated": False,
        "text": "done",
    },
    "artifacts": lambda r: {
        "operation": "artifacts",
        "repo": r.repo,
        "run_id": r.run_id,
        "truncated": False,
    },
    "releases": lambda r: {
        "operation": "releases",
        "repo": r.repo,
        "releases_truncated": False,
        "tags_truncated": False,
    },
    "pr_heads": lambda r: {
        "operation": "pr_heads",
        "repo": r.repo,
        "truncated": False,
    },
    "pr_head_facts": lambda r: {
        "operation": "pr_head_facts",
        **_pr(r),
        "head_sha": HEAD,
    },
    "pr_files": lambda r: {
        "operation": "pr_files",
        **_pr(r),
        "truncated": False,
    },
    "commit_parents": lambda r: {
        "operation": "commit_parents",
        "repo": r.repo,
        "head_sha": r.head_sha,
    },
    "merged_pr_search": lambda r: {
        "operation": "merged_pr_search",
        "repo": r.repo,
        "ticket_id": r.ticket_id,
        "truncated": False,
    },
    "required_contexts": lambda r: {
        "operation": "required_contexts",
        "repo": r.repo,
        "branch": r.branch,
    },
    "commit_check_rollup": lambda r: {
        "operation": "commit_check_rollup",
        "repo": r.repo,
        "head_sha": r.head_sha,
        "truncated": False,
    },
    "check_run_annotations": lambda r: {
        "operation": "check_run_annotations",
        "repo": r.repo,
        "check_run_id": r.check_run_id,
        "truncated": False,
    },
    "commit_statuses": lambda r: {
        "operation": "commit_statuses",
        "repo": r.repo,
        "head_sha": r.head_sha,
        "truncated": False,
        "statuses": [
            {
                "id": 3,
                "context": "fable-review-gate",
                "state": "success",
                "target_url": "https://example.invalid/verdict",
            }
        ],
    },
    "commit_check_runs": lambda r: {
        "operation": "commit_check_runs",
        "repo": r.repo,
        "head_sha": r.head_sha,
        "check_name": r.check_name,
        "truncated": False,
        "check_runs": [
            {
                "id": 9,
                "name": r.check_name or "ci",
                "app_slug": "github-actions",
                "status": "completed",
                "conclusion": "success",
            }
        ],
    },
    "code_scanning_alerts": lambda r: {
        "operation": "code_scanning_alerts",
        "repo": r.repo,
        "ref": f"refs/pull/{r.pr_number}/merge",
        "available": True,
        "truncated": False,
        "alerts": [{"number": 3, "rule_id": "py/example", "severity": "error"}],
    },
    "pr_review_threads": lambda r: {
        "operation": "pr_review_threads",
        **_pr(r),
        "total_count": 1,
        "truncated": False,
        "threads": [
            {
                "thread_id": "PRRT_kwDOExample0001",
                "is_resolved": False,
                "is_outdated": False,
                "path": "src/example.py",
                "line": 12,
                "root_comment_id": 2410010001,
                "comment_count": 1,
                "comments": [
                    {
                        "comment_id": 2410010001,
                        "author": "review-bot",
                        "created_at": "2026-10-23T21:04:11Z",
                        "url": f"https://github.com/{r.repo}/pull/77#discussion_r1",
                        "body": "needs a bound",
                        "body_truncated": False,
                    }
                ],
            }
        ],
    },
    "merged_pr": lambda r: {
        "operation": "merged_pr",
        "repo": r.repo,
        "pr_number": r.pr_number,
        "state": "MERGED",
        "merged": True,
        "head_sha": HEAD,
        "head_ref": "omn-1-x",
        "base_ref": "dev",
        "merge_commit_sha": MOVED,
        "merged_at": "2026-10-10T18:00:00Z",
    },
}


def _install(monkeypatch: pytest.MonkeyPatch, bus: FakeBus) -> None:
    @contextlib.asynccontextmanager
    async def opened(_: dict[str, object]) -> AsyncIterator[FakeBus]:
        yield bus

    monkeypatch.setattr(scm_cli, "_open_bus", opened)


def _watcher(tmp_path: Path, *, age: timedelta = timedelta(minutes=1)) -> Path:
    tick = (datetime.now(UTC) - age).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = {
        "schema": 1,
        "last_tick": tick,
        "prs": {
            "omnimarket#77": {
                "cls": "pending",
                "reason": "1 pending: CI Summary",
                "blocked": False,
                "handoff": None,
                "ci": {
                    "read_at": tick,
                    "red": [],
                    "pending": ["CI Summary"],
                    "cancelled": [],
                    "red_facts": [],
                    "runs": [["CI Summary", "in_progress", None, tick]],
                    "detail": [["CI Summary", "9001", tick]],
                },
                "facts": {
                    "number": 77,
                    "node_id": NODE_ID,
                    "title": "feat(OMN-20913): x",
                    "state": "OPEN",
                    "draft": False,
                    "armed": False,
                    "author": "a",
                    "base": "dev",
                    "head_ref": "jonah/omn-20913-x",
                    "head_sha": HEAD,
                    "labels": [],
                    "body": "long body",
                },
            },
            "omnimarket#70": {
                "cls": "merged",
                "facts": {"number": 70, "state": "MERGED", "base": "dev"},
            },
        },
        "merges": {
            "omnimarket#70": {"merge_sha": "c" * 40, "base": "dev"},
        },
    }
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


def _run(args: list[str]) -> Result:
    return CliRunner().invoke(scm_cli.scm_group, args, catch_exceptions=False)


def _answer(result: Result) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return loaded


# -------------------------------------------------------------- the table


def test_the_bus_is_opened_with_the_command_line_bus_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def opener(
        *, bus: str, lane: str | None, kafka_bootstrap: str | None, root: Path | None
    ) -> object:
        seen.update(bus=bus, lane=lane, kafka_bootstrap=kafka_bootstrap, root=root)
        return object()

    monkeypatch.setattr(scm_cli, "open_lab_run_bus", opener)
    scm_cli._open_bus(
        {
            "bus": "kafka",
            "bus_lane": "dev",
            "kafka_bootstrap": None,
            "omnibase_path": Path("/w"),
        }
    )
    assert seen == {
        "bus": "kafka",
        "lane": "dev",
        "kafka_bootstrap": None,
        "root": Path("/w"),
    }


def test_every_contract_operation_has_exactly_one_verb() -> None:
    for node in EnumScmNode:
        declared = sorted(contract_operations(node))
        served = sorted(s.operation for s in SCM_VERBS if s.node is node)
        assert declared, node
        assert served == declared, node


def test_no_refused_verb_is_also_served() -> None:
    served = {s.verb for s in SCM_VERBS}
    assert served.isdisjoint({r.verb for r in SCM_REFUSED_VERBS})
    assert len(served) == len(SCM_VERBS)


# ------------------------------------------------------- bus-answered verbs

_READ_ARGS: dict[str, list[str]] = {
    "pr-view": [f"{REPO}#77", "--source", "bus"],
    "pr-status": [f"{REPO}#77", "--source", "bus"],
    "pr-checks": [f"{REPO}#77", "--source", "bus"],
    "pr-list": [REPO, "--source", "bus"],
    "open-pr-facts": [REPO, "--source", "bus"],
    "pr-merge-commit": [f"{REPO}#77", "--source", "bus"],
    "pr-review": [f"{REPO}#77"],
    "pr-ticket": [f"{REPO}#77"],
    "branch-protection": [REPO, "--branch", "dev"],
    "run-list": [REPO, "--branch", "dev", "--limit", "5"],
    "run-view": [REPO, "--run-id", "11"],
    "job-log": [REPO, "--job-id", "12", "--tail-bytes", "1024"],
    "job-log-fill": [REPO, "--job-id", "12", "--tail-bytes", "1024"],
    "run-download": [REPO, "--run-id", "11"],
    "release-list": [REPO],
    "pr-heads": [REPO, "--source", "bus"],
    "commit-check-runs": [
        REPO,
        "--head-sha",
        "a" * 40,
        "--check-name",
        "repo-evidence / dod-verify",
    ],
    "commit-statuses": [REPO, "--head-sha", "a" * 40],
    "pr-merged": [f"{REPO}#77"],
    "pr-threads": [f"{REPO}#77"],
    "code-scanning-alerts": [f"{REPO}#77"],
    "pr-head-facts": [f"{REPO}#77"],
    "pr-files": [f"{REPO}#77"],
    "commit-parents": [REPO, "--head-sha", "a" * 40],
    "merged-pr-search": [REPO, "--ticket-id", "OMN-20913"],
    "required-contexts": [REPO, "--branch", "dev"],
    "commit-check-rollup": [REPO, "--head-sha", "a" * 40],
    "check-run-annotations": [REPO, "--check-run-id", "11"],
}
_WRITE_ARGS: dict[str, list[str]] = {
    "pr-create": [
        REPO,
        "--head",
        "omn-20913-scratch-1",
        "--base",
        "dev",
        "--title",
        "scratch",
        "--body",
        "b",
        "--draft",
    ],
    "pr-edit": [f"{REPO}#77", "--title", "t2", "--head-sha", HEAD],
    "pr-ready": [f"{REPO}#77", "--head-sha", HEAD],
    "pr-close": [
        f"{REPO}#77",
        "--head-sha",
        HEAD,
        "--run",
        "run-1",
        "--claims-dir",
        "/tmp/claims",
    ],
    "pr-comment": [f"{REPO}#77", "--body", "hello"],
    "pr-thread-reply": [f"{REPO}#77", "--thread", "2410010001", "--body", "hello"],
    "pr-thread-resolve": [
        f"{REPO}#77",
        "--review-thread",
        "PRRT_kwDOExample0001",
    ],
    "pr-review-post": [f"{REPO}#77", "--body", "hello", "--head-sha", HEAD],
    "workflow-run": [REPO, "--workflow", "ci.yml", "--ref", "dev", "--input", "a=b"],
    "check-run-create": [
        REPO,
        "--name",
        "lab/check",
        "--head-sha",
        HEAD,
        "--status",
        "completed",
        "--conclusion",
        "success",
        "--output-title",
        "Lab check",
        "--output-summary",
        "Passed.",
    ],
    "commit-status-create": [
        REPO,
        "--sha",
        HEAD,
        "--state",
        "success",
        "--target-url",
        "https://example.invalid/verdict",
    ],
    "required-context-apply": [
        REPO,
        "--branch",
        "dev",
        "--required-context",
        "fable-review-gate",
    ],
    "pr-label": [f"{REPO}#77", "--add", "ci:ready", "--head-sha", HEAD],
    "variable-set": [REPO, "--variable", "LAB_VAR_ONE"],
    "variable-get": [REPO, "--variable", "LAB_VAR_ONE"],
    "runner-list": [REPO],
    "runner-remove": [REPO, "--runner", "example-runner-1"],
    "runner-group-get": [REPO, "--group-id", "7"],
    "runner-group-member-add": [
        REPO,
        "--group-id",
        "7",
        "--runner",
        "example-runner-1",
    ],
    "runner-group-member-list": [REPO, "--group-id", "7"],
    "org-secret-set": [REPO, "--secret", "KAFKA_SASL_USERNAME"],
    "repo-secret-set": [REPO, "--secret", "KAFKA_SASL_USERNAME"],
}


def test_every_served_verb_is_exercised() -> None:
    assert set(_READ_ARGS) | set(_WRITE_ARGS) == {s.verb for s in SCM_VERBS}


@pytest.mark.parametrize("verb_name", sorted(_READ_ARGS))
def test_read_verb_publishes_typed_command_and_returns_terminal(
    monkeypatch: pytest.MonkeyPatch, verb_name: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    spec = next(s for s in SCM_VERBS if s.verb == verb_name)

    result = _run([verb_name, *_READ_ARGS[verb_name]])

    assert result.exit_code == 0, result.output
    assert len(bus.published) == 1
    topic, envelope = bus.published[0]
    assert topic == GATEWAY.command
    sent = ModelGithubGatewayRequest.model_validate(envelope["payload"])
    assert sent.operation.value == spec.operation
    answer = _answer(result)
    assert answer["source"] == "bus"
    assert answer["outcome"] == "completed"
    assert answer["result"]["operation"] == spec.operation
    assert answer["bus"]["terminal_topic"] == GATEWAY.success
    assert answer["bus"]["terminal_offset"] == "42"
    assert answer["bus"]["terminal_partition"] == 0
    assert answer["bus"]["command_envelope_id"] == envelope["envelope_id"]
    assert answer["bus"]["correlation_id"] == str(sent.correlation_id)


def test_job_log_passes_the_window_and_step_into_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    step = "Pre-apply: provision contract-declared Kafka topics"
    result = _run(
        [
            "job-log",
            REPO,
            "--job-id",
            "12",
            "--step",
            step,
            "--offset-bytes",
            "4096",
            "--length-bytes",
            "2048",
        ]
    )

    assert result.exit_code == 0, result.output
    sent = ModelGithubGatewayRequest.model_validate(bus.published[0][1]["payload"])
    assert (sent.job_id, sent.step, sent.offset_bytes, sent.length_bytes) == (
        12,
        step,
        4096,
        2048,
    )


def test_job_log_refuses_a_length_without_offset_or_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = CliRunner().invoke(
        scm_cli.scm_group, ["job-log", REPO, "--job-id", "12", "--length-bytes", "9"]
    )

    assert result.exit_code != 0
    assert "length_bytes needs offset_bytes or step" in result.output
    assert bus.published == []


def test_run_view_returns_step_timestamps_without_an_additional_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = f"/repos/{REPO}/actions/runs/11/jobs?filter=all&per_page=100&page=1"
    transport = RecordedGatewayTransport(
        [
            JsonExchange(
                get(path),
                json_response(
                    {
                        "total_count": 1,
                        "jobs": [run_job(1, attempt=1, conclusion="success")],
                    }
                ),
            )
        ]
    )

    class GatewayBus(FakeBus):
        def _respond(
            self, topic: str, payload: dict[str, Any]
        ) -> tuple[str, dict[str, Any]]:
            assert topic == GATEWAY.command
            request = ModelGithubGatewayRequest.model_validate(payload)
            response = ModelGithubGatewayResponse(
                correlation_id=request.correlation_id,
                result=dispatch(request, transport),
            )
            return GATEWAY.success, response.model_dump(mode="json")

    bus = GatewayBus()
    _install(monkeypatch, bus)
    result = _run(["run-view", REPO, "--run-id", "11"])

    assert result.exit_code == 0, result.output
    answer = _answer(result)
    assert answer["outcome"] == "completed"
    assert answer["result"]["operation"] == "run_jobs"
    steps = answer["result"]["jobs"][0]["steps"]
    assert [(step["started_at"], step["completed_at"]) for step in steps] == [
        ("2026-10-10T18:01:00Z", "2026-10-10T18:01:02Z"),
        ("2026-10-10T18:01:02Z", "2026-10-10T18:09:00Z"),
    ]
    assert len(bus.published) == 1
    assert bus.published[0][1]["payload"]["operation"] == "run_jobs"
    transport.assert_drained()
    assert transport.sent == [get(path)]
    declared = sorted(contract_operations(EnumScmNode.GATEWAY))
    assert len(declared) == 28
    assert declared == sorted(
        spec.operation for spec in SCM_VERBS if spec.node is EnumScmNode.GATEWAY
    )


@pytest.mark.parametrize("verb_name", sorted(_WRITE_ARGS))
def test_write_verb_publishes_typed_command_and_returns_terminal(
    monkeypatch: pytest.MonkeyPatch, verb_name: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    spec = next(s for s in SCM_VERBS if s.verb == verb_name)

    result = _run([verb_name, *_WRITE_ARGS[verb_name], "--lane", "lane-x"])

    assert result.exit_code == 0, result.output
    topic, envelope = bus.published[0]
    assert topic == WRITE.command
    sent = ModelRepoWriteRequest.model_validate(envelope["payload"])
    assert sent.operation.value == spec.operation
    assert sent.requested_by_lane == "lane-x"
    answer = _answer(result)
    assert answer["outcome"] == "completed"
    assert answer["bus"]["terminal_topic"] == WRITE.success
    assert answer["result"]["operation"] == spec.operation


_PR_OPENED = f"PR-OPENED {REPO}#77 https://github.com/{REPO}/pull/77"


def test_pr_create_pr_opened_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeBus())
    result = _run(["pr-create", *_WRITE_ARGS["pr-create"], "--lane", "lane-x"])

    assert result.exit_code == 0, result.output
    assert result.stderr.strip().splitlines()[-1] == _PR_OPENED


def test_pr_create_pr_opened_line_is_printed_for_a_replayed_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ReplayBus(FakeBus):
        def _respond(
            self, topic: str, payload: dict[str, Any]
        ) -> tuple[str, dict[str, Any]]:
            terminal_topic, answer = super()._respond(topic, payload)
            return terminal_topic, {**answer, "replayed": True}

    _install(monkeypatch, ReplayBus())
    result = _run(["pr-create", *_WRITE_ARGS["pr-create"], "--lane", "lane-x"])

    assert result.exit_code == 0, result.output
    assert _answer(result)["result"]["replayed"] is True
    assert result.stderr.strip().splitlines()[-1] == _PR_OPENED


def test_pr_create_pr_opened_line_is_absent_for_a_failed_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, FakeBus(fail_writes=True))
    result = _run(["pr-create", *_WRITE_ARGS["pr-create"], "--lane", "lane-x"])

    assert result.exit_code == scm_cli.EXIT_FAILED, result.output
    assert "PR-OPENED" not in result.output


def test_pr_create_pr_opened_line_is_absent_for_other_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, FakeBus())
    result = _run(["pr-comment", *_WRITE_ARGS["pr-comment"], "--lane", "lane-x"])

    assert result.exit_code == 0, result.output
    assert "PR-OPENED" not in result.output


def test_pr_create_pr_opened_survives_trim(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeBus())
    result = _run(["pr-create", *_WRITE_ARGS["pr-create"], "--lane", "lane-x"])

    assert result.exit_code == 0, result.output
    stdout_lines = result.stdout.strip().splitlines()
    assert len(stdout_lines) == 1
    assert json.loads(stdout_lines[0])["result"]["pr_number"] == 77
    # `2>&1 | tail -5 | cut -c1-300`
    trimmed = [line[:300] for line in result.output.splitlines()[-5:]]
    assert trimmed[-1] == _PR_OPENED


# The request fields the runtime deployed before check_run_create accepts
# (node_github_repo_write_effect contract 1.2.0). Its request model forbids
# extra inputs, so a write envelope that names any other field is refused with
# ONEX_CORE_345 before the handler runs, whatever its value. A client that is
# newer than the runtime must still send only these for every older operation.
_CONTRACT_1_2_0_FIELDS = frozenset(
    {
        "correlation_id",
        "operation",
        "repo",
        "idempotency_key",
        "requested_by_lane",
        "requested_by_run",
        "claim",
        "pr_number",
        "expected_head_sha",
        "title",
        "body",
        "head",
        "base",
        "draft",
        "workflow",
        "ref",
        "inputs",
        "claims_dir",
        "dry_run",
    }
)


def _contract_1_2_0_request() -> type[BaseModel]:
    fields: dict[str, Any] = {
        name: (info.annotation, info)
        for name, info in ModelRepoWriteRequest.model_fields.items()
        if name in _CONTRACT_1_2_0_FIELDS
    }
    assert set(fields) == _CONTRACT_1_2_0_FIELDS
    model: type[BaseModel] = create_model(
        "ModelRepoWriteRequestContract120",
        __config__=ConfigDict(frozen=True, extra="forbid"),
        **fields,
    )
    return model


@pytest.mark.parametrize(
    "verb_name",
    sorted(
        set(_WRITE_ARGS)
        - {
            "check-run-create",
            "commit-status-create",
            "required-context-apply",
            "pr-thread-reply",
            "pr-thread-resolve",
            "pr-review-post",
            "pr-label",
            "variable-set",
            "variable-get",
            "runner-list",
            "runner-remove",
            "runner-group-get",
            "runner-group-member-add",
            "runner-group-member-list",
            "org-secret-set",
            "repo-secret-set",
        }
    ),
)
def test_older_write_envelopes_validate_against_the_deployed_contract(
    monkeypatch: pytest.MonkeyPatch, verb_name: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)

    result = _run([verb_name, *_WRITE_ARGS[verb_name], "--lane", "lane-x"])

    assert result.exit_code == 0, result.output
    _, envelope = bus.published[0]
    payload = envelope["payload"]
    assert set(payload) <= _CONTRACT_1_2_0_FIELDS, sorted(
        set(payload) - _CONTRACT_1_2_0_FIELDS
    )
    _contract_1_2_0_request().model_validate(payload)
    assert (
        ModelRepoWriteRequest.model_validate(payload).model_dump(mode="json") == payload
    )


def test_pr_thread_resolve_carries_the_review_thread_node_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(
        ["pr-thread-resolve", *_WRITE_ARGS["pr-thread-resolve"], "--lane", "lane-x"]
    )
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["operation"] == "pr_thread_resolve"
    assert payload["review_thread_id"] == "PRRT_kwDOExample0001"
    assert "thread_comment_id" not in payload


def test_pr_thread_reply_carries_the_thread_id_as_an_integer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    body_file = tmp_path / "reply.md"
    body_file.write_text("Fixed in the head commit.\n", encoding="utf-8")

    result = _run(
        [
            "pr-thread-reply",
            f"{REPO}#77",
            "--thread",
            "2410010001",
            "--body-file",
            str(body_file),
            "--lane",
            "lane-x",
        ]
    )

    assert result.exit_code == 0, result.output
    topic, envelope = bus.published[0]
    assert topic == WRITE.command
    assert envelope["payload"]["thread_comment_id"] == 2410010001
    sent = ModelRepoWriteRequest.model_validate(envelope["payload"])
    assert sent.operation is EnumRepoWriteOperation.PR_THREAD_REPLY
    assert (sent.pr_number, sent.thread_comment_id) == (77, 2410010001)
    assert sent.body == "Fixed in the head commit.\n"
    assert sent.expected_head_sha is None


def test_pr_label_carries_the_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(["pr-label", *_WRITE_ARGS["pr-label"], "--lane", "lane-x"])
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["operation"] == "pr_label"
    assert payload["add_labels"] == ["ci:ready"]
    assert payload["remove_labels"] is None
    assert "review_thread_id" not in payload
    assert payload["pr_number"] == 77
    assert payload["expected_head_sha"] == HEAD


@pytest.mark.parametrize("verb_name", ["variable-set", "variable-get"])
def test_variable_verbs_carry_the_name_and_never_a_value(
    monkeypatch: pytest.MonkeyPatch, verb_name: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run([verb_name, *_WRITE_ARGS[verb_name], "--lane", "lane-x"])
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["variable_name"] == "LAB_VAR_ONE"
    assert payload["operation"] == "repo_" + verb_name.replace("-", "_")
    assert payload["pr_number"] is None
    assert "value" not in payload
    assert payload["expected_head_sha"] is None


@pytest.mark.parametrize("verb_name", ["variable-set", "variable-get"])
def test_variable_verbs_refuse_a_typed_value_and_a_missing_name(
    monkeypatch: pytest.MonkeyPatch, verb_name: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    typed = _run([verb_name, REPO, "--variable", "LAB_VAR_ONE", "--value", "x"])
    assert typed.exit_code != 0
    missing = _run([verb_name, REPO, "--lane", "lane-x"])
    assert missing.exit_code != 0
    assert bus.published == []


def test_runner_list_carries_no_runner_name(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(["runner-list", *_WRITE_ARGS["runner-list"], "--lane", "lane-x"])
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["operation"] == "runner_list"
    assert "runner_name" not in payload
    assert payload["pr_number"] is None
    assert payload["expected_head_sha"] is None


def test_runner_remove_carries_the_name_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(["runner-remove", *_WRITE_ARGS["runner-remove"], "--lane", "lane-x"])
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["operation"] == "runner_remove"
    assert payload["runner_name"] == "example-runner-1"
    assert payload["pr_number"] is None
    assert payload["expected_head_sha"] is None
    sent = ModelRepoWriteRequest.model_validate(payload)
    assert sent.operation is EnumRepoWriteOperation.RUNNER_REMOVE


def test_runner_group_get_carries_the_group_id_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(
        ["runner-group-get", *_WRITE_ARGS["runner-group-get"], "--lane", "lane-x"]
    )
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["operation"] == "runner_group_get"
    assert payload["runner_group_id"] == 7
    assert "runner_name" not in payload
    assert payload["pr_number"] is None
    assert payload["expected_head_sha"] is None
    sent = ModelRepoWriteRequest.model_validate(payload)
    assert sent.operation is EnumRepoWriteOperation.RUNNER_GROUP_GET


def test_runner_group_get_prints_the_compact_outcome_line_the_done_gate_greps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The contract's integration check greps the CLI's last line for the compact outcome."""
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(
        ["runner-group-get", *_WRITE_ARGS["runner-group-get"], "--lane", "lane-x"]
    )
    assert result.exit_code == 0, result.output
    line = result.stdout.strip().splitlines()[-1]
    assert '"outcome":"completed"' in line
    # the spaced form json.dumps writes by default is what a compact grep would miss
    assert '"outcome": "completed"' not in line


def test_runner_group_get_refuses_a_missing_group_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    missing = _run(["runner-group-get", REPO, "--lane", "lane-x"])
    assert missing.exit_code != 0
    assert bus.published == []


def test_runner_remove_refuses_a_missing_name_and_runner_list_a_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    missing = _run(["runner-remove", REPO, "--lane", "lane-x"])
    assert missing.exit_code != 0
    typed = _run(
        ["runner-list", REPO, "--runner", "example-runner-1", "--lane", "lane-x"]
    )
    assert typed.exit_code != 0
    assert bus.published == []


def test_pr_label_needs_a_label(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(["pr-label", f"{REPO}#77", "--head-sha", HEAD, "--lane", "lane-x"])
    assert result.exit_code != 0
    assert bus.published == []


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ([], "--thread"),
        (["--thread", "0"], "--thread"),
        (["--thread", "abc"], "--thread"),
        (["--thread", "5"], "body"),
    ],
)
def test_pr_thread_reply_usage_errors_do_not_open_the_bus(
    monkeypatch: pytest.MonkeyPatch, extra: list[str], message: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(["pr-thread-reply", f"{REPO}#77", "--lane", "lane-x", *extra])
    assert result.exit_code == 2, result.output
    assert message in result.output
    assert bus.published == []


def test_pr_thread_reply_key_is_stable_per_thread_and_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    args = ["pr-thread-reply", *_WRITE_ARGS["pr-thread-reply"], "--lane", "lane-x"]
    other_thread = ["5" if value == "2410010001" else value for value in args]
    for command in (args, args, other_thread):
        assert _run(command).exit_code == 0
    keys = [envelope["payload"]["idempotency_key"] for _, envelope in bus.published]
    assert keys[0] == keys[1]
    assert keys[2] != keys[0]


def test_pr_threads_sends_the_gateway_a_pr_scoped_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(["pr-threads", f"{REPO}#77", "--limit", "5"])
    assert result.exit_code == 0, result.output
    topic, envelope = bus.published[0]
    assert topic == GATEWAY.command
    sent = ModelGithubGatewayRequest.model_validate(envelope["payload"])
    assert (sent.operation.value, sent.pr_number, sent.limit) == (
        "pr_review_threads",
        77,
        5,
    )
    thread = _answer(result)["result"]["threads"][0]
    assert thread["root_comment_id"] == 2410010001
    assert thread["is_resolved"] is False


def test_write_idempotency_key_is_stable_across_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    args = ["pr-comment", *_WRITE_ARGS["pr-comment"], "--lane", "lane-x"]
    _run(args)
    _run(args)
    keys = [envelope["payload"]["idempotency_key"] for _, envelope in bus.published]
    assert keys[0] == keys[1]
    assert (
        bus.published[0][1]["correlation_id"] != bus.published[1][1]["correlation_id"]
    )


# ------------------------------------------- pr-close carries the claim (OMN-21067)


def _take_claim(claims: Path, *, lane: str, run: str, number: int = 77) -> None:
    """Take a claim in ``claims`` the way pr_claim_registry_cli.py does.

    The CLI files the claim under the key as typed, so ``OmniNode-ai/...``
    lands in ``OmniNode-ai--...json``, not the lowercase canonical name.
    """
    from omnimarket.nodes.node_pr_claim_registry_effect.handlers.handler_pr_claim_registry import (
        HandlerPrClaimRegistry,
    )

    taken = HandlerPrClaimRegistry().handle(
        ModelPrClaimRegistryRequest(
            operation=EnumPrClaimOperation.ACQUIRE,
            claims_dir=str(claims),
            now=(datetime.now(UTC) - timedelta(seconds=30)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            instance_id_path=str(claims / "instance-id"),
            host="caller-host",
            pr_key=f"{REPO}#{number}",
            run_id=run,
            action="close",
            lane_id=lane,
        )
    )
    assert taken.succeeded


def _close_args(claims: Path, *extra: str) -> list[str]:
    return [
        "pr-close",
        f"{REPO}#77",
        "--head-sha",
        HEAD,
        "--run",
        "run-1",
        "--claims-dir",
        str(claims),
        "--lane",
        "lane-x",
        *extra,
    ]


def _published_close(bus: FakeBus) -> ModelRepoWriteRequest:
    (topic, envelope), *rest = bus.published
    assert topic == WRITE.command
    assert rest == []
    return ModelRepoWriteRequest.model_validate(envelope["payload"])


def test_pr_close_sends_the_claim_the_caller_took(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # AC1: the claim is in the caller's registry; the command carries it, and
    # not the caller's directory, which the effect's runtime cannot read.
    _take_claim(tmp_path, lane="lane-x", run="run-1")
    bus = FakeBus()
    _install(monkeypatch, bus)

    result = _run(_close_args(tmp_path))

    assert result.exit_code == 0, result.output
    sent = _published_close(bus)
    assert sent.claims_dir is None
    assert sent.claim is not None
    assert (sent.claim.lane_id, sent.claim.claimed_by_run, sent.claim.action) == (
        "lane-x",
        "run-1",
        "close",
    )
    assert sent.claim.pr_key == f"{REPO.lower()}#77"
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    # the effect accepts exactly what the CLI sent
    assert carried_claim_refusal(sent.claim, sent, now) is None


def test_pr_close_reads_the_claim_from_the_default_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    claims = tmp_path / "pr-queue" / "claims"
    _take_claim(claims, lane="lane-x", run="run-1")
    monkeypatch.delenv("ONEX_PR_CLAIMS_DIR", raising=False)
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path))
    bus = FakeBus()
    _install(monkeypatch, bus)

    args = _close_args(tmp_path)
    del args[args.index("--claims-dir") : args.index("--claims-dir") + 2]
    result = _run(args)

    assert result.exit_code == 0, result.output
    assert _published_close(bus).claim is not None


def test_pr_close_with_no_claim_sends_none_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # AC2: no claim in the caller's registry: nothing is carried, so the
    # effect refuses it; the CLI never invents one.
    bus = FakeBus()
    _install(monkeypatch, bus)

    result = _run(_close_args(tmp_path))

    sent = _published_close(bus)
    assert sent.claim is None
    assert sent.claims_dir is None
    assert f"no live claim on {REPO.lower()}#77" in result.output


def test_pr_close_does_not_carry_a_claim_on_another_pr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _take_claim(tmp_path, lane="lane-x", run="run-1", number=78)
    bus = FakeBus()
    _install(monkeypatch, bus)
    _run(_close_args(tmp_path))
    assert _published_close(bus).claim is None


def test_the_claim_does_not_change_the_idempotency_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # a retry after a heartbeat must stay the same write
    _take_claim(tmp_path, lane="lane-x", run="run-1")
    bus = FakeBus()
    _install(monkeypatch, bus)
    _run(_close_args(tmp_path))
    (tmp_path / f"{REPO.replace('/', '--')}--77.json").unlink()
    _run(_close_args(tmp_path))
    keys = [envelope["payload"]["idempotency_key"] for _, envelope in bus.published]
    assert keys[0] == keys[1]


def test_failed_write_terminal_exits_one_on_the_failure_topic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, FakeBus(fail_writes=True))
    result = _run(["pr-ready", *_WRITE_ARGS["pr-ready"], "--lane", "lane-x"])
    assert result.exit_code == scm_cli.EXIT_FAILED
    answer = _answer(result)
    assert answer["outcome"] == "failed"
    assert answer["bus"]["terminal_topic"] == WRITE.failure
    assert answer["result"]["reason"] == "head_moved"


@pytest.fixture
def retry_pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    pauses: list[float] = []
    monkeypatch.setattr("time.sleep", pauses.append)
    return pauses


def _install_bus_attempts(
    monkeypatch: pytest.MonkeyPatch, attempts: list[FakeBus | Exception]
) -> list[FakeBus | Exception]:
    opened_attempts: list[FakeBus | Exception] = []

    @contextlib.asynccontextmanager
    async def opened(_: dict[str, object]) -> AsyncIterator[FakeBus]:
        attempt = attempts[len(opened_attempts)]
        opened_attempts.append(attempt)
        if isinstance(attempt, Exception):
            raise attempt
        yield attempt

    monkeypatch.setattr(scm_cli, "_open_bus", opened)
    return opened_attempts


def test_read_retries_timeout_with_a_fresh_correlation_id(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float]
) -> None:
    unanswered, completed = FakeBus(answer=False), FakeBus()
    opened = _install_bus_attempts(monkeypatch, [unanswered, completed])

    result = _run(["pr-view", *_READ_ARGS["pr-view"], "--timeout-s", "0.01"])

    assert result.exit_code == 0, result.output
    answer = _answer(result)
    assert answer["outcome"] == "completed"
    assert answer["attempts"] == 2
    assert len(result.stdout.strip().splitlines()) == 1
    assert len(opened) == 2
    envelopes = [bus.published[0][1] for bus in (unanswered, completed)]
    ids = [envelope["correlation_id"] for envelope in envelopes]
    assert len(set(ids)) == 2
    for envelope in envelopes:
        assert envelope["payload"]["correlation_id"] == envelope["correlation_id"]
    assert answer["bus"]["correlation_id"] == ids[-1]
    assert retry_pauses == [20]


def test_read_exhausts_three_unanswered_attempts(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float]
) -> None:
    bus = FakeBus(answer=False)
    _install(monkeypatch, bus)

    result = _run(["pr-view", *_READ_ARGS["pr-view"], "--timeout-s", "0.01"])

    assert result.exit_code == scm_cli.EXIT_NO_TERMINAL, result.output
    answer = _answer(result)
    assert answer["status"] == "no_terminal"
    assert answer["attempts"] == 3
    assert len(result.stdout.strip().splitlines()) == 1
    assert len(bus.published) == 3
    ids = [envelope["correlation_id"] for _, envelope in bus.published]
    assert len(set(ids)) == 3
    assert answer["correlation_id"] == ids[-1]
    assert retry_pauses == [20, 20]


@pytest.mark.parametrize("error_type", [LabRunBusError, InfraConnectionError])
def test_read_retries_when_the_bus_does_not_open(
    monkeypatch: pytest.MonkeyPatch,
    retry_pauses: list[float],
    error_type: type[Exception],
) -> None:
    bus = FakeBus()
    opened = _install_bus_attempts(monkeypatch, [error_type("unavailable"), bus])

    result = _run(["pr-view", *_READ_ARGS["pr-view"]])

    assert result.exit_code == 0, result.output
    assert _answer(result)["attempts"] == 2
    assert len(opened) == 2
    assert len(bus.published) == 1
    assert retry_pauses == [20]


@pytest.mark.parametrize("error_type", [LabRunBusError, InfraConnectionError])
def test_read_exhausts_three_bus_unavailable_attempts(
    monkeypatch: pytest.MonkeyPatch,
    retry_pauses: list[float],
    error_type: type[Exception],
) -> None:
    opened = _install_bus_attempts(
        monkeypatch, [error_type("unavailable") for _ in range(3)]
    )

    result = _run(["pr-view", *_READ_ARGS["pr-view"]])

    assert result.exit_code == scm_cli.EXIT_BUS_UNAVAILABLE, result.output
    assert len(opened) == 3
    assert "bus:" in result.stderr
    assert "unavailable" in result.stderr
    assert retry_pauses == [20, 20]


def test_read_failed_terminal_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float]
) -> None:
    class FailedReadBus(FakeBus):
        def _respond(
            self, topic: str, payload: dict[str, Any]
        ) -> tuple[str, dict[str, Any]]:
            assert topic == GATEWAY.command
            return GATEWAY.success, {"outcome": "failed", "error": "read refused"}

    bus = FailedReadBus()
    opened = _install_bus_attempts(monkeypatch, [bus])

    result = _run(["pr-view", *_READ_ARGS["pr-view"]])

    assert result.exit_code == scm_cli.EXIT_FAILED, result.output
    assert _answer(result)["outcome"] == "failed"
    assert _answer(result)["attempts"] == 1
    assert len(opened) == len(bus.published) == 1
    assert retry_pauses == []


def test_write_timeout_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float]
) -> None:
    bus = FakeBus(answer=False)
    opened = _install_bus_attempts(monkeypatch, [bus])

    result = _run(
        [
            "pr-create",
            *_WRITE_ARGS["pr-create"],
            "--lane",
            "lane-x",
            "--timeout-s",
            "0.01",
        ]
    )

    assert result.exit_code == scm_cli.EXIT_NO_TERMINAL, result.output
    assert _answer(result)["status"] == "no_terminal"
    assert _answer(result)["attempts"] == 1
    assert len(opened) == len(bus.published) == 1
    assert bus.published[0][0] == WRITE.command
    assert retry_pauses == []


_Reason = Literal[
    "no_consumer_for_topic",
    "consumer_present_no_terminal",
    "consumer_evidence_unreadable",
]


def _install_evidence(monkeypatch: pytest.MonkeyPatch, reason: _Reason) -> list[str]:
    """Make the post-timeout broker read answer ``reason``; returns the topics it read."""
    from omnimarket.handlers.scm import handler_scm_consumer_diagnostics as diagnostics
    from omnimarket.models.scm.model_scm_consumer_evidence import (
        ModelScmConsumerEvidence,
    )

    read: list[str] = []

    async def diagnose(
        opened: object, node: EnumScmNode, topic: str
    ) -> ModelScmConsumerEvidence:
        read.append(topic)
        return ModelScmConsumerEvidence(
            reason=reason,
            command_topic=topic,
            physical_topic=topic,
            consumer_count=0 if reason == "no_consumer_for_topic" else None,
        )

    monkeypatch.setattr(diagnostics, "diagnose_scm_timeout", diagnose)
    return read


_WRITE_VERBS = ("pr-create", "pr-comment")


def _write_args(verb: str) -> list[str]:
    return [verb, *_WRITE_ARGS[verb], "--lane", "lane-x", "--timeout-s", "0.01"]


@pytest.mark.parametrize("verb", _WRITE_VERBS)
def test_write_retries_when_no_consumer_and_keeps_its_idempotency_key(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float], verb: str
) -> None:
    """The recreate window of 2026-10-31: no consumer for 103 s, then one rejoins."""
    unanswered, completed = FakeBus(answer=False), FakeBus()
    opened = _install_bus_attempts(monkeypatch, [unanswered, completed])
    read = _install_evidence(monkeypatch, "no_consumer_for_topic")

    result = _run(_write_args(verb))

    assert result.exit_code == 0, result.output
    answer = _answer(result)
    assert answer["outcome"] == "completed"
    assert answer["attempts"] == 2
    assert len(result.stdout.strip().splitlines()) == 1
    assert len(opened) == 2
    assert read == [WRITE.command]
    first, second = unanswered.published[0][1], completed.published[0][1]
    assert unanswered.published[0][0] == completed.published[0][0] == WRITE.command
    assert first["correlation_id"] != second["correlation_id"]
    assert second["payload"]["correlation_id"] == second["correlation_id"]
    assert first["payload"]["idempotency_key"] == second["payload"]["idempotency_key"]
    assert answer["bus"]["correlation_id"] == second["correlation_id"]
    assert retry_pauses == [20]


@pytest.mark.parametrize("verb", _WRITE_VERBS)
def test_write_retries_when_no_consumer_exhausts_three_attempts(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float], verb: str
) -> None:
    bus = FakeBus(answer=False)
    _install(monkeypatch, bus)
    _install_evidence(monkeypatch, "no_consumer_for_topic")

    result = _run(_write_args(verb))

    assert result.exit_code == scm_cli.EXIT_NO_TERMINAL, result.output
    answer = _answer(result)
    assert answer["status"] == "no_terminal"
    assert answer["reason"] == "no_consumer_for_topic"
    assert answer["consumer_count"] == 0
    assert answer["attempts"] == 3
    assert len(bus.published) == 3
    keys = {envelope["payload"]["idempotency_key"] for _, envelope in bus.published}
    assert len(keys) == 1
    assert answer["correlation_id"] == bus.published[-1][1]["correlation_id"]
    assert retry_pauses == [20, 20]


@pytest.mark.parametrize(
    "reason", ["consumer_present_no_terminal", "consumer_evidence_unreadable"]
)
@pytest.mark.parametrize("verb", _WRITE_VERBS)
def test_write_is_not_republished_unless_the_broker_shows_no_consumer(
    monkeypatch: pytest.MonkeyPatch,
    retry_pauses: list[float],
    verb: str,
    reason: _Reason,
) -> None:
    bus = FakeBus(answer=False)
    opened = _install_bus_attempts(monkeypatch, [bus])
    _install_evidence(monkeypatch, reason)

    result = _run(_write_args(verb))

    assert result.exit_code == scm_cli.EXIT_NO_TERMINAL, result.output
    answer = _answer(result)
    assert answer["reason"] == reason
    assert answer["attempts"] == 1
    assert len(opened) == len(bus.published) == 1
    assert retry_pauses == []


@pytest.mark.parametrize("error_type", [LabRunBusError, InfraConnectionError])
def test_write_is_not_republished_when_the_bus_does_not_open(
    monkeypatch: pytest.MonkeyPatch,
    retry_pauses: list[float],
    error_type: type[Exception],
) -> None:
    opened = _install_bus_attempts(monkeypatch, [error_type("unavailable")])

    result = _run(_write_args("pr-create"))

    assert result.exit_code == scm_cli.EXIT_BUS_UNAVAILABLE, result.output
    assert len(opened) == 1
    assert retry_pauses == []


@pytest.mark.parametrize(
    "reason", ["consumer_present_no_terminal", "consumer_evidence_unreadable"]
)
@pytest.mark.parametrize("verb", _WRITE_VERBS)
def test_write_is_not_republished_after_retry_when_consumer_evidence_changes(
    monkeypatch: pytest.MonkeyPatch,
    retry_pauses: list[float],
    verb: str,
    reason: _Reason,
) -> None:
    from omnimarket.handlers.scm import handler_scm_consumer_diagnostics as diagnostics
    from omnimarket.models.scm.model_scm_consumer_evidence import (
        ModelScmConsumerEvidence,
    )

    first, second = FakeBus(answer=False), FakeBus(answer=False)
    opened = _install_bus_attempts(monkeypatch, [first, second])
    reasons: list[_Reason] = ["no_consumer_for_topic", reason]
    read: list[str] = []

    async def diagnose(
        opened: object, node: EnumScmNode, topic: str
    ) -> ModelScmConsumerEvidence:
        current = reasons[len(read)]
        read.append(topic)
        return ModelScmConsumerEvidence(
            reason=current,
            command_topic=topic,
            physical_topic=topic,
            consumer_count=0 if current == "no_consumer_for_topic" else None,
        )

    monkeypatch.setattr(diagnostics, "diagnose_scm_timeout", diagnose)

    result = _run(_write_args(verb))

    assert result.exit_code == scm_cli.EXIT_NO_TERMINAL, result.output
    answer = _answer(result)
    assert answer["reason"] == reason
    assert answer["attempts"] == 2
    assert len(opened) == 2
    assert read == [WRITE.command, WRITE.command]
    assert len(first.published) == len(second.published) == 1
    assert answer["correlation_id"] == second.published[0][1]["correlation_id"]
    assert retry_pauses == [20]


@pytest.mark.parametrize("error_type", [LabRunBusError, InfraConnectionError])
@pytest.mark.parametrize("verb", _WRITE_VERBS)
def test_write_is_not_republished_after_retry_when_bus_does_not_open(
    monkeypatch: pytest.MonkeyPatch,
    retry_pauses: list[float],
    verb: str,
    error_type: type[Exception],
) -> None:
    first = FakeBus(answer=False)
    opened = _install_bus_attempts(monkeypatch, [first, error_type("unavailable")])
    read = _install_evidence(monkeypatch, "no_consumer_for_topic")

    result = _run(_write_args(verb))

    assert result.exit_code == scm_cli.EXIT_BUS_UNAVAILABLE, result.output
    assert len(opened) == 2
    assert len(first.published) == 1
    assert read == [WRITE.command]
    assert retry_pauses == [20]


def test_timeout_with_unknown_transport_does_not_invent_no_consumers(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float]
) -> None:
    _install(monkeypatch, FakeBus(answer=False))
    result = _run(["release-list", REPO, "--timeout-s", "0.01"])
    answer = _answer(result)
    assert result.exit_code == scm_cli.EXIT_NO_TERMINAL
    assert answer["reason"] == "consumer_evidence_unreadable"
    assert answer["consumer_count"] is None
    assert answer["command_topic"] == GATEWAY.command


def test_successful_terminal_does_not_probe_consumer_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.handlers.scm import handler_scm_consumer_diagnostics as diagnostics

    async def unexpected(*args: object) -> None:
        pytest.fail("successful terminal must not need broker admin access")

    monkeypatch.setattr(diagnostics, "diagnose_scm_timeout", unexpected)
    _install(monkeypatch, FakeBus())
    assert _run(["release-list", REPO]).exit_code == 0


def test_no_terminal_exits_75(
    monkeypatch: pytest.MonkeyPatch, retry_pauses: list[float]
) -> None:
    _install(monkeypatch, FakeBus(answer=False))
    result = _run(["release-list", REPO, "--timeout-s", "0.05"])
    assert result.exit_code == scm_cli.EXIT_NO_TERMINAL
    assert json.loads(result.stdout)["status"] == "no_terminal"


def test_a_bus_refusal_exits_69_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch,
    retry_pauses: list[float],
) -> None:
    class RefusingBus(FakeBus):
        async def subscribe(self, topic: str, *args: Any, **kwargs: Any) -> Any:
            raise InfraConnectionError(f"TopicAuthorizationFailedError: {topic}")

    _install(monkeypatch, RefusingBus())
    result = CliRunner().invoke(scm_cli.scm_group, ["release-list", REPO])
    assert result.exit_code == scm_cli.EXIT_BUS_UNAVAILABLE
    assert "TopicAuthorizationFailedError" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


@pytest.mark.parametrize("stage", ["open", "subscribe", "publish", "timeout_then_open"])
def test_job_log_dispatch_receipt_marks_only_possible_gateway_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    retry_pauses: list[float],
    stage: str,
) -> None:
    marker = tmp_path / "dispatch.json"
    marker.write_text('{"command_may_have_run":false}')

    class FailingBus(FakeBus):
        async def subscribe_ungrouped(self, topic, on_message):
            if stage == "subscribe":
                raise InfraConnectionError("subscription refused before publication")
            return await super().subscribe_ungrouped(topic, on_message)

        async def publish(self, *args, **kwargs):
            # Publication is the first point where the gateway might run, including
            # a broker failure whose acknowledgement leaves its outcome unknown.
            assert json.loads(marker.read_text()) == {"command_may_have_run": True}
            if stage == "publish":
                raise InfraConnectionError("publish acknowledgement lost")
            return await super().publish(*args, **kwargs)

    unavailable = InfraConnectionError("bus unavailable")
    if stage == "open":
        attempts = [unavailable] * 3
    elif stage == "timeout_then_open":
        attempts = [FailingBus(answer=False), unavailable, unavailable]
    else:
        attempts = [FailingBus()] * 3
    _install_bus_attempts(monkeypatch, attempts)
    result = _run(
        [
            "job-log",
            REPO,
            "--job-id",
            "77",
            "--timeout-s",
            "0.01",
            "--dispatch-receipt",
            str(marker),
        ]
    )
    assert result.exit_code == scm_cli.EXIT_BUS_UNAVAILABLE, result.output
    assert json.loads(marker.read_text()) == {
        "command_may_have_run": stage in {"publish", "timeout_then_open"}
    }


def test_write_expected_head_comes_from_the_watcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    state = _watcher(tmp_path)
    result = _run(
        ["pr-ready", f"{REPO}#77", "--lane", "lane-x", "--watcher-state", str(state)]
    )
    assert result.exit_code == 0, result.output
    assert bus.published[0][1]["payload"]["expected_head_sha"] == HEAD


def test_write_without_a_head_anywhere_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    state = _watcher(tmp_path)
    result = CliRunner().invoke(
        scm_cli.scm_group,
        ["pr-ready", f"{REPO}#5", "--lane", "lane-x", "--watcher-state", str(state)],
    )
    assert result.exit_code == 2
    assert "--head-sha" in result.output
    assert bus.published == []


# ------------------------------------------------------------- local reads


@pytest.mark.parametrize(
    ("verb_name", "target", "key", "value"),
    [
        ("pr-view", f"{REPO}#77", "head_sha", HEAD),
        ("pr-status", f"{REPO}#77", "class", "pending"),
        ("pr-checks", f"{REPO}#77", "pending", ["CI Summary"]),
        ("pr-view", f"{REPO}#77", "node_id", NODE_ID),
        ("pr-status", f"{REPO}#77", "node_id", NODE_ID),
        ("pr-list", REPO, "count", 1),
        ("pr-merge-commit", f"{REPO}#70", "merge_commit_sha", "c" * 40),
    ],
)
def test_state_reads_are_answered_from_the_watcher_before_the_bus(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    verb_name: str,
    target: str,
    key: str,
    value: object,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    state = _watcher(tmp_path)
    result = _run([verb_name, target, "--watcher-state", str(state)])
    assert result.exit_code == 0, result.output
    answer = _answer(result)
    assert answer["source"] == "watcher"
    assert answer["bus"] is None
    assert answer["result"][key] == value
    assert bus.published == []


def test_pr_list_names_each_open_pr_node_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(monkeypatch, FakeBus())
    state = _watcher(tmp_path)
    answer = _answer(_run(["pr-list", REPO, "--watcher-state", str(state)]))
    assert [pr["node_id"] for pr in answer["result"]["prs"]] == [NODE_ID]


def test_a_watcher_state_without_node_ids_prints_null(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(monkeypatch, FakeBus())
    state = _watcher(tmp_path)
    raw = json.loads(state.read_text(encoding="utf-8"))
    del raw["prs"]["omnimarket#77"]["facts"]["node_id"]
    state.write_text(json.dumps(raw), encoding="utf-8")
    answer = _answer(_run(["pr-view", f"{REPO}#77", "--watcher-state", str(state)]))
    assert answer["result"]["node_id"] is None


def test_pr_view_leaves_the_body_out_of_the_local_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(monkeypatch, FakeBus())
    state = _watcher(tmp_path)
    answer = _answer(_run(["pr-view", f"{REPO}#77", "--watcher-state", str(state)]))
    assert "body" not in answer["result"]


def test_stale_watcher_sends_an_open_pr_read_to_the_bus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    state = _watcher(tmp_path, age=timedelta(minutes=30))
    result = _run(["pr-status", f"{REPO}#77", "--watcher-state", str(state)])
    assert result.exit_code == 0, result.output
    assert _answer(result)["source"] == "bus"
    assert [topic for topic, _ in bus.published] == [GATEWAY.command]


def test_stale_watcher_still_answers_a_merged_pr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    state = _watcher(tmp_path, age=timedelta(days=2))
    result = _run(["pr-view", f"{REPO}#70", "--watcher-state", str(state)])
    assert _answer(result)["source"] == "watcher"
    assert bus.published == []


def test_source_local_never_asks_the_bus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    state = _watcher(tmp_path, age=timedelta(minutes=30))
    result = CliRunner().invoke(
        scm_cli.scm_group,
        ["pr-checks", f"{REPO}#77", "--source", "local", "--watcher-state", str(state)],
    )
    assert result.exit_code == scm_cli.EXIT_LOCAL_UNANSWERED
    assert bus.published == []


def test_merge_commit_is_answered_from_the_canonical_clone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    clone = tmp_path / "omnimarket"
    clone.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(clone), *args],
            check=True,
            capture_output=True,
            text=True,
            env={
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.invalid",
                "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            },
        ).stdout.strip()

    git("init", "-q", "-b", "dev")
    git("commit", "-q", "--allow-empty", "-m", "feat: other (#12)")
    git("commit", "-q", "--allow-empty", "-m", "feat(OMN-1): the change (#88)")
    sha = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/dev", sha)
    git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/dev")

    result = _run(
        [
            "pr-merge-commit",
            f"{REPO}#88",
            "--watcher-state",
            str(tmp_path / "absent.json"),
            "--clone",
            str(clone),
        ]
    )
    answer = _answer(result)
    assert answer["source"] == "clone"
    assert answer["result"]["merge_commit_sha"] == sha
    assert bus.published == []


# ------------------------------------------------- pr-heads (OMN-20977)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
}


def _git_in(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(_GIT_ENV),
    ).stdout.strip()


def _origin_and_clone(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A bare origin with PR head refs and a clone whose dev history merged #88.

    #88 was squash-merged (its head branch deleted); #89 is open on a live
    branch; #90 was never merged and its branch is gone.
    """
    work = tmp_path / "work"
    work.mkdir()
    _git_in(work, "init", "-q", "-b", "dev")
    _git_in(work, "commit", "-q", "--allow-empty", "-m", "feat: base (#12)")
    base = _git_in(work, "rev-parse", "HEAD")
    heads: dict[str, str] = {}
    for number, branch in (("88", "jonah/omn-1-merged"), ("89", "jonah/omn-1-open")):
        _git_in(work, "checkout", "-q", "-b", branch, base)
        _git_in(work, "commit", "-q", "--allow-empty", "-m", f"work {number}")
        heads[number] = _git_in(work, "rev-parse", "HEAD")
    _git_in(work, "checkout", "-q", "-b", "jonah/omn-1-dropped", base)
    _git_in(work, "commit", "-q", "--allow-empty", "-m", "work 90")
    heads["90"] = _git_in(work, "rev-parse", "HEAD")
    _git_in(work, "checkout", "-q", "dev")
    _git_in(work, "commit", "-q", "--allow-empty", "-m", "feat(OMN-1): merged (#88)")
    heads["merge"] = _git_in(work, "rev-parse", "HEAD")

    origin = tmp_path / "origin.git"
    _git_in(tmp_path, "init", "-q", "--bare", str(origin))
    _git_in(work, "push", "-q", str(origin), "dev", "jonah/omn-1-open")
    for number in ("88", "89", "90"):
        _git_in(
            work, "push", "-q", str(origin), f"{heads[number]}:refs/pull/{number}/head"
        )
    clone = tmp_path / "omnimarket"
    _git_in(tmp_path, "clone", "-q", "-b", "dev", str(origin), str(clone))
    return clone, heads


def test_pr_heads_is_answered_from_the_canonical_clone_over_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    clone, heads = _origin_and_clone(tmp_path)

    result = _run(
        [
            "pr-heads",
            REPO,
            "--source",
            "local",
            "--clone",
            str(clone),
            "--watcher-state",
            str(tmp_path / "absent.json"),
        ]
    )

    assert result.exit_code == 0, result.output
    answer = _answer(result)
    assert answer["source"] == "clone"
    assert answer["bus"] is None
    assert bus.published == []
    prs = {pr["number"]: pr for pr in answer["result"]["prs"]}
    assert answer["result"]["operation"] == "pr_heads"
    assert prs[88]["state"] == "MERGED"
    assert prs[88]["head_oid"] == heads["88"]
    assert prs[88]["merge_commit_sha"] == heads["merge"]
    # the merged branch is gone from origin, so the clone cannot name it
    assert prs[88]["head_ref"] is None
    # a clone cannot tell open from closed: never merged reads UNMERGED
    assert prs[89]["state"] == "UNMERGED"
    assert prs[89]["head_ref"] == "jonah/omn-1-open"
    assert prs[90]["state"] == "UNMERGED"
    assert prs[90]["merge_commit_sha"] is None


def test_pr_heads_overlays_the_watcher_and_narrows_by_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(monkeypatch, FakeBus())
    clone, heads = _origin_and_clone(tmp_path)
    tick = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "schema": 1,
                "last_tick": tick,
                "prs": {
                    "omnimarket#89": {
                        "facts": {
                            "number": 89,
                            "state": "OPEN",
                            "head_ref": "jonah/omn-1-open",
                            "head_sha": heads["89"],
                            "base": "dev",
                        }
                    }
                },
                "merges": {
                    "omnimarket#88": {
                        "head_ref": "jonah/omn-1-merged",
                        "head_sha": heads["88"],
                        "merge_sha": heads["merge"],
                        "merged_at": tick,
                        "base": "dev",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    base = ["pr-heads", REPO, "--source", "local", "--clone", str(clone)]

    answer = _answer(_run([*base, "--watcher-state", str(state)]))
    prs = {pr["number"]: pr for pr in answer["result"]["prs"]}
    assert prs[88]["head_ref"] == "jonah/omn-1-merged"
    assert prs[88]["merged_at"] == tick
    assert prs[89]["state"] == "OPEN"
    assert answer["watcher_tick"] == tick

    narrowed = _answer(
        _run([*base, "--watcher-state", str(state), "--head-sha", heads["88"]])
    )
    assert [pr["number"] for pr in narrowed["result"]["prs"]] == [88]


def test_pr_heads_without_a_clone_is_unanswered_locally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.delenv("ONEX_SCM_CLONE_ROOT", raising=False)
    result = CliRunner().invoke(
        scm_cli.scm_group,
        [
            "pr-heads",
            REPO,
            "--source",
            "local",
            "--watcher-state",
            str(tmp_path / "absent.json"),
        ],
    )
    assert result.exit_code == scm_cli.EXIT_LOCAL_UNANSWERED
    assert "no canonical clone" in result.output
    assert bus.published == []


# --------------------------------------------------------- refused verbs


@pytest.mark.parametrize("verb_name", sorted(r.verb for r in SCM_REFUSED_VERBS))
def test_verbs_with_no_node_operation_name_the_landing_controller(
    monkeypatch: pytest.MonkeyPatch, verb_name: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = CliRunner().invoke(
        scm_cli.scm_group, [verb_name, f"{REPO}#77", "--squash"]
    )
    assert result.exit_code == scm_cli.EXIT_USAGE
    assert "landing controller" in result.output
    assert "/omni:pr-handoff" in result.output
    assert bus.published == []


def test_verbs_table_lists_served_and_refused() -> None:
    result = _run(["verbs"])
    table = json.loads(result.stdout)
    assert {v["verb"] for v in table["served"]} == {s.verb for s in SCM_VERBS}
    assert {v["verb"] for v in table["refused"]} == {r.verb for r in SCM_REFUSED_VERBS}


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [("completed", "success"), ("queued", None), ("in_progress", None)],
)
def test_check_run_create_cli_maps_head_and_output(
    monkeypatch: pytest.MonkeyPatch, status: str, conclusion: str | None
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    args = [
        "check-run-create",
        REPO,
        "--name",
        "lab/check",
        "--head-sha",
        HEAD,
        "--status",
        status,
        "--output-title",
        "Lab check",
        "--output-summary",
        "Passed.",
        "--lane",
        "lane-x",
    ]
    if conclusion is not None:
        args += ["--conclusion", conclusion]
    result = _run(args)
    assert result.exit_code == 0, result.output
    assert len(bus.published) == 1
    topic, envelope = bus.published[0]
    assert topic == WRITE.command
    sent = ModelRepoWriteRequest.model_validate(envelope["payload"])
    assert sent.operation.value == "check_run_create"
    assert sent.head_sha == HEAD
    assert sent.expected_head_sha is None
    assert sent.name == "lab/check"
    assert sent.status == status
    assert sent.conclusion == conclusion
    assert sent.output is not None
    assert sent.output.title == "Lab check"
    assert sent.output.summary == "Passed."


@pytest.mark.parametrize(
    ("extra", "missing"),
    [
        (["--status", "queued"], "head_sha"),
        (
            ["--head-sha", HEAD, "--status", "queued", "--output-title", "Lab"],
            "summary",
        ),
        (["--head-sha", HEAD, "--status", "completed"], "conclusion"),
    ],
)
def test_invalid_check_run_cli_does_not_open_bus(
    monkeypatch: pytest.MonkeyPatch, extra: list[str], missing: str
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(
        ["check-run-create", REPO, "--name", "lab/check", "--lane", "lane-x", *extra]
    )
    assert result.exit_code == 2, result.output
    assert missing in result.output
    assert bus.published == []


def test_check_run_retry_key_includes_head_and_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    args = ["check-run-create", *_WRITE_ARGS["check-run-create"], "--lane", "lane-x"]
    for command in (
        args,
        args,
        [MOVED if value == HEAD else value for value in args],
        ["Changed." if value == "Passed." else value for value in args],
    ):
        result = _run(command)
        assert result.exit_code == 0, result.output
    keys = [envelope["payload"]["idempotency_key"] for _, envelope in bus.published]
    assert keys[0] == keys[1]
    assert len(set(keys)) == 3


# The in-memory bus hosts the selected contract in process (OMN-21279, AC3): each
# command below gets a real terminal envelope from the canonical node, not a fake bus.


def test_pr_create_dry_run_returns_a_real_terminal_without_runtime_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BIFROST_BASE_CONTRACT_PATH", raising=False)
    result = CliRunner().invoke(
        scm_cli.scm_group,
        [
            "pr-create",
            "OmniNode-ai/omnimarket",
            "--head",
            "omn-21279-scm-inprocess-terminal",
            "--base",
            "dev",
            "--title",
            "In-process terminal probe",
            "--body",
            "Dry run",
            "--lane",
            "scm-inprocess-test",
            "--bus",
            "inmemory",
            "--timeout-s",
            "0.1",
            "--dry-run",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert answer["outcome"] == "completed"
    assert answer["result"]["mode"] == "dry_run"
    assert answer["bus"]["terminal_topic"].endswith("github-repo-write-completed.v1")
    assert answer["bus"]["terminal_envelope_id"]
    assert answer["bus"]["correlation_id"] == answer["result"]["correlation_id"]


def test_pr_close_without_a_claim_returns_the_failure_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_PR_CLAIMS_DIR", str(tmp_path))
    result = CliRunner().invoke(
        scm_cli.scm_group,
        [
            "pr-close",
            "OmniNode-ai/omnimarket#4000",
            "--head-sha",
            "a" * 40,
            "--run",
            "inprocess-test",
            "--lane",
            "scm-inprocess-test",
            "--bus",
            "inmemory",
            "--timeout-s",
            "0.1",
            "--dry-run",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 1, result.output
    answer = json.loads(result.stdout)
    assert answer["outcome"] == "failed"
    assert answer["result"]["reason"] == "claim_not_held"
    assert answer["bus"]["terminal_topic"].endswith("github-repo-write-failed.v1")
    assert answer["bus"]["terminal_envelope_id"]


def test_pr_threads_uses_the_gateway_handler_and_returns_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_github_repo_gateway_effect.handlers import (
        handler_github_repo_gateway as gateway,
    )
    from tests.nodes.node_github_repo_gateway_effect.test_github_repo_gateway_review_threads import (
        _pages,
        _transport,
    )

    transport = _transport(_pages())

    async def token(_operation: str, _repo: str) -> GithubCredential:
        return GithubCredential(
            SecretStr("recorded-transport-token"), EnumGithubIdentity.APP, "test"
        )

    monkeypatch.setattr(gateway, "resolve_read_credential_async", token)
    monkeypatch.setattr(gateway, "RealGitHubReadTransport", lambda _token: transport)
    result = CliRunner().invoke(
        scm_cli.scm_group,
        [
            "pr-threads",
            "OmniNode-ai/omnimarket#4000",
            "--bus",
            "inmemory",
            "--timeout-s",
            "0.1",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    answer = json.loads(result.stdout)
    assert answer["outcome"] == "completed"
    assert answer["result"]["operation"] == "pr_review_threads"
    assert answer["result"]["total_count"] == 4
    assert len(answer["result"]["threads"]) == 3
    assert answer["bus"]["terminal_envelope_id"]
    assert transport.exchanges == []


def test_gateway_boundary_failure_is_reported_as_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_github_repo_gateway_effect.handlers import (
        handler_github_repo_gateway as gateway,
    )

    async def token(_operation: str, _repo: str) -> GithubCredential:
        raise RuntimeError("credential unavailable")

    monkeypatch.setattr(gateway, "resolve_read_credential_async", token)
    result = CliRunner().invoke(
        scm_cli.scm_group,
        [
            "pr-threads",
            "OmniNode-ai/omnimarket#4000",
            "--bus",
            "inmemory",
            "--timeout-s",
            "0.1",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 1, result.output
    answer = json.loads(result.stdout)
    assert answer["outcome"] == "failed"
    assert answer["result"]["status"] == "failed"
    assert answer["bus"]["terminal_envelope_id"]


def test_node_owned_dispatch_tracking_refuses_before_publish_when_receipt_cannot_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_lane_github_budget_effect import track_gateway_dispatch

    bus = FakeBus()
    marker = tmp_path / "missing-parent" / "dispatch.json"
    tracked = track_gateway_dispatch(bus, marker)
    _install(monkeypatch, tracked)
    with pytest.raises(FileNotFoundError):
        _run(["job-log", REPO, "--job-id", "77"])

    assert bus.published == []
    assert not marker.exists()


def test_org_secret_set_carries_the_secret_name_and_never_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(
        ["org-secret-set", *_WRITE_ARGS["org-secret-set"], "--lane", "lane-x"]
    )
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["operation"] == "org_secret_set"
    assert payload["secret_name"] == "KAFKA_SASL_USERNAME"
    assert not {"value", "encrypted_value", "secret_value"} & set(payload)
    assert payload["pr_number"] is None
    sent = ModelRepoWriteRequest.model_validate(payload)
    assert sent.operation is EnumRepoWriteOperation.ORG_SECRET_SET


def test_org_secret_set_refuses_a_missing_secret_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    missing = _run(["org-secret-set", REPO, "--lane", "lane-x"])
    assert missing.exit_code != 0
    assert bus.published == []


def test_repo_secret_set_names_the_repository_and_never_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(
        ["repo-secret-set", *_WRITE_ARGS["repo-secret-set"], "--lane", "lane-x"]
    )
    assert result.exit_code == 0, result.output
    payload = bus.published[0][1]["payload"]
    assert payload["operation"] == "repo_secret_set"
    assert payload["repo"] == REPO
    assert payload["secret_name"] == "KAFKA_SASL_USERNAME"
    assert not {"value", "encrypted_value", "secret_value"} & set(payload)
    sent = ModelRepoWriteRequest.model_validate(payload)
    assert sent.operation is EnumRepoWriteOperation.REPO_SECRET_SET


@pytest.mark.parametrize(
    ("flags", "dry_run"), [([], False), (["--dry-run"], True)], ids=["write", "dry"]
)
def test_repo_secret_set_dry_run_flag_reaches_the_request(
    monkeypatch: pytest.MonkeyPatch, flags: list[str], dry_run: bool
) -> None:
    bus = FakeBus()
    _install(monkeypatch, bus)
    result = _run(
        [
            "repo-secret-set",
            *_WRITE_ARGS["repo-secret-set"],
            "--lane",
            "lane-x",
            *flags,
        ]
    )
    assert result.exit_code == 0, result.output
    assert len(bus.published) == 1
    sent = ModelRepoWriteRequest.model_validate(bus.published[0][1]["payload"])
    assert sent.operation is EnumRepoWriteOperation.REPO_SECRET_SET
    assert sent.dry_run is dry_run
