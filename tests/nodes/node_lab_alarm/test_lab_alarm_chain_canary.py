# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""delegation_chain_canary keeps the old lab alarm script's rule (OMN-23936).

The rule: the newest completed scheduled run of chain-canary.yml on dev raises when it is not a success or is
older than 180 minutes, and a healthy run raises nothing. An unreadable source is INDETERMINATE with its
reason, never OK.

Each case runs the real handler behind the runtime adapter (GatewayCanaryRunSource) with only the gateway
read replaced, so the reply the gateway returns is what decides. The persistence bound is 1, which is the old
script's "raise on the run that breaches".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_gateway_node_skew import GatewayReadError
from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import (
    GatewayCanaryRunSource,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryCanaryRunSource,
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_chain_canary import (
    HandlerDelegationChainCanary,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_chain_canary import (
    EnumDelegationChainCanaryOutcome,
    ModelDelegationChainCanaryCommand,
    ModelDelegationChainCanaryResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelConditionPersistence,
    ModelDelegationChainCanarySettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import ProtocolCanaryRunSource
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_DELIVER = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)

_SETTINGS = ModelDelegationChainCanarySettings(
    repository="example-org/example-repo",
    workflow="chain-canary.yml",
    branch="dev",
    events=("schedule",),
    max_age_seconds=180 * 60,
    per_page=20,
    timeout_seconds=45,
    persistence=ModelConditionPersistence(persist_runs=1, streak_path="streaks.json"),
)


def _run(
    run_id: int,
    conclusion: str | None,
    *,
    age: timedelta = timedelta(minutes=10),
    event: str = "schedule",
    status: str = "completed",
    created_at: str | None = None,
) -> ModelWorkflowRunSummary:
    stamp = created_at if created_at is not None else (_NOW - age).isoformat()
    return ModelWorkflowRunSummary(
        id=run_id,
        name="chain-canary",
        workflow_id=1,
        head_branch="dev",
        head_sha="a" * 40,
        event=event,
        status=status,
        conclusion=conclusion,
        run_number=run_id,
        run_attempt=1,
        created_at=stamp,
        updated_at=stamp,
        html_url=f"https://example.invalid/runs/{run_id}",
    )


class _Gateway:
    """The one gateway read: returns the listing it holds, or raises what it holds."""

    def __init__(
        self,
        runs: tuple[ModelWorkflowRunSummary, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.runs = runs
        self.error = error
        self.requests: list[ModelGithubGatewayRequest] = []

    def read(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ModelWorkflowRunsResult(
            repo=request.repo, runs=list(self.runs), truncated=False
        )


class _Rig:
    def __init__(self, source: ProtocolCanaryRunSource) -> None:
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        self.handler = HandlerDelegationChainCanary(
            settings=_SETTINGS,
            source=source,
            streaks=InMemoryGrowthStreaks(),
            delivery=HandlerLabAlarmDeliver(
                overlay=ModelDeliveryOverlay.model_validate(
                    yaml.safe_load(
                        (_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8")
                    )
                ),
                channel=self.channel,
                ledger=self.ledger,
                state=InMemoryDeliveryState(),
                clock=lambda: _NOW,
            ),
            clock=lambda: _NOW,
        )

    def tick(self) -> ModelDelegationChainCanaryResult:
        return self.handler.handle(
            ModelDelegationChainCanaryCommand(correlation_id="chain-canary")
        )


def _rig(*runs: ModelWorkflowRunSummary) -> tuple[_Rig, _Gateway]:
    gateway = _Gateway(runs)
    return _Rig(GatewayCanaryRunSource(_SETTINGS, client=gateway)), gateway


def _assert_raised(rig: _Rig, result: ModelDelegationChainCanaryResult) -> None:
    assert result.outcome is EnumDelegationChainCanaryOutcome.ALARM
    assert len(result.alarms) == 1
    assert len(rig.channel.posts) == 1
    assert len(result.delivery) == 1
    assert result.delivery[0].startswith("delegation_chain_canary:")


def test_delegation_chain_canary_reads_the_scheduled_completed_runs_of_dev() -> None:
    rig, gateway = _rig(_run(1, "success"))
    rig.tick()
    [request] = gateway.requests
    assert (request.workflow, request.branch) == ("chain-canary.yml", "dev")
    assert (request.event, request.status) == ("schedule", "completed")


@pytest.mark.parametrize(
    "conclusion",
    [
        "failure",
        "cancelled",
        "timed_out",
        "startup_failure",
        "skipped",
        "neutral",
        "action_required",
        None,
    ],
)
def test_delegation_chain_canary_raises_when_the_newest_run_is_not_a_success(
    conclusion: str | None,
) -> None:
    rig, _ = _rig(_run(2, conclusion), _run(1, "success", age=timedelta(minutes=70)))
    _assert_raised(rig, rig.tick())


def test_delegation_chain_canary_raises_when_a_green_run_is_older_than_180_minutes() -> (
    None
):
    rig, _ = _rig(_run(1, "success", age=timedelta(minutes=180, seconds=1)))
    _assert_raised(rig, rig.tick())


def test_delegation_chain_canary_raises_when_no_scheduled_run_has_completed() -> None:
    rig, _ = _rig()
    _assert_raised(rig, rig.tick())


@pytest.mark.parametrize("age", [timedelta(minutes=1), timedelta(minutes=180)])
def test_delegation_chain_canary_does_not_raise_on_a_healthy_fact(
    age: timedelta,
) -> None:
    rig, _ = _rig(
        _run(2, "success", age=age), _run(1, "failure", age=timedelta(hours=5))
    )
    result = rig.tick()
    assert result.outcome is EnumDelegationChainCanaryOutcome.OK
    assert result.alarms == ()
    assert rig.channel.posts == []


@pytest.mark.parametrize(
    "newer",
    [
        _run(2, "success", age=timedelta(minutes=1), event="workflow_dispatch"),
        _run(2, None, age=timedelta(minutes=1), status="in_progress"),
    ],
)
def test_delegation_chain_canary_a_run_that_is_not_a_completed_schedule_hides_nothing(
    newer: ModelWorkflowRunSummary,
) -> None:
    rig, _ = _rig(newer, _run(1, "failure"))
    _assert_raised(rig, rig.tick())


@pytest.mark.parametrize(
    ("gateway", "reason_text"),
    [
        (_Gateway(error=GatewayReadError("HTTP 503 from the gateway")), "HTTP 503"),
        (
            _Gateway((_run(7, "success", created_at="not-a-time"),)),
            "run 7 carries an unreadable created_at",
        ),
    ],
)
def test_indeterminate_when_the_runtime_adapter_cannot_read(
    gateway: _Gateway, reason_text: str
) -> None:
    rig = _Rig(GatewayCanaryRunSource(_SETTINGS, client=gateway))
    result = rig.tick()
    assert result.outcome is EnumDelegationChainCanaryOutcome.INDETERMINATE
    assert result.reasons == ("canary-runs-unreadable",)
    assert reason_text in result.evidence
    assert result.alarms == ()
    assert rig.channel.posts == []


def test_indeterminate_from_the_in_memory_adapter_carries_its_reason() -> None:
    result = _Rig(InMemoryCanaryRunSource(error="connection refused")).tick()
    assert result.outcome is EnumDelegationChainCanaryOutcome.INDETERMINATE
    assert result.failure == "indeterminate:canary-runs-unreadable"
    assert "connection refused" in result.evidence


def test_indeterminate_read_does_not_clear_an_open_alarm_as_healthy() -> None:
    rig, gateway = _rig(_run(2, "failure"))
    _assert_raised(rig, rig.tick())
    gateway.error = GatewayReadError("HTTP 503 from the gateway")
    assert rig.tick().outcome is EnumDelegationChainCanaryOutcome.INDETERMINATE
    gateway.error = None
    rig.tick()
    assert len(rig.channel.posts) == 1, "the episode stayed open across the unread tick"
