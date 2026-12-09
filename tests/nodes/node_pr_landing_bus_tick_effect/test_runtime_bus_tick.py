# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The unit's pass: each host reads the unanswered requests and serves the ones it gets the lease for (OMN-19998).

Golden: a request is served by the first host's pass and is no longer unanswered for the second.
Control: an overlay that enables act mode, and a host with no name, are refused before the log is read.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.landing_tick_record import ModelLandingTickRecord
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_bus_tick import (
    bus_tick_topics,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_bus_tick_overlay import (
    ModelBusTickOverlay,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.runtime_bus_tick import (
    main,
    request_once,
    run_once,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_orchestrator import (
    ModelTickSnapshot,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = (
    ROOT
    / "tests"
    / "fixtures"
    / "pr_landing_tick_replay"
    / "scenario_s22_green_disarmed_hold_release.json"
)
NODE = ROOT / "src" / "omnimarket" / "nodes" / "node_pr_landing_bus_tick_effect"
TOPICS = bus_tick_topics()


def _overlay(**changes: object) -> ModelBusTickOverlay:
    document = yaml.safe_load(
        (NODE / "bus_tick.overlay.example.yaml").read_text(encoding="utf-8")
    )
    return ModelBusTickOverlay.model_validate(
        {**document, "scope": "acme/infra", **changes}
    )


def _log() -> tuple[InMemoryTopicLog, Callable[[], datetime]]:
    facts = ModelTickSnapshot.model_validate_json(
        FIXTURE.read_text(encoding="utf-8")
    ).facts
    at = facts.observed_at + timedelta(seconds=30)

    def clock() -> datetime:
        return at

    log = InMemoryTopicLog(clock)
    record = ModelLandingTickRecord(
        correlation_id=uuid4(), tick=facts.tick, facts=facts, provenance="test"
    )
    log.append(TOPICS.facts, str(facts.tick), record.model_dump_json().encode("utf-8"))
    return log, clock


def test_a_request_is_served_by_one_pass_and_answered_for_the_next() -> None:
    log, clock = _log()
    asked = request_once(_overlay(), requested_by="test", log=log, clock=clock)

    code, line = run_once(
        _overlay(), log=log, environ={"ONEX_HOST_NAME": "h051"}, clock=clock
    )
    again_code, again = run_once(
        _overlay(), log=log, environ={"ONEX_HOST_NAME": "h053"}, clock=clock
    )

    assert (code, line["status"], line["host"]) == (0, "served", "h051")
    assert line["requests"] == 1
    assert line["completed"] == 1
    ticks = line["ticks"]
    assert isinstance(ticks, list)
    assert ticks[0]["correlation_id"] == asked["correlation_id"]
    assert (again_code, again["status"], again["requests"]) == (0, "no_requests", 0)
    assert len(log.records(TOPICS.completed)) == 1


def test_a_failed_tick_exits_one() -> None:
    log = InMemoryTopicLog()
    request_once(_overlay(), requested_by="test", log=log)

    code, line = run_once(_overlay(), log=log, environ={"ONEX_HOST_NAME": "h053"})

    assert (code, line["status"], line["failed"]) == (1, "failed", 1)
    ticks = line["ticks"]
    assert isinstance(ticks, list)
    assert ticks[0]["failure_reason"] == "facts_missing"


def test_act_mode_is_refused_before_the_log_is_read() -> None:
    code, line = run_once(
        _overlay(act_enabled=True),
        log=InMemoryTopicLog(),
        environ={"ONEX_HOST_NAME": "h053"},
    )

    assert (code, line["status"]) == (3, "act_refused")


def test_a_host_with_no_name_serves_nothing() -> None:
    log, clock = _log()
    request_once(_overlay(), requested_by="test", log=log, clock=clock)

    code, line = run_once(_overlay(), log=log, environ={}, clock=clock)

    assert (code, line["status"]) == (3, "overlay_refused")
    assert log.records(TOPICS.lease) == ()


def test_the_probe_reads_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--probe"]) == 0
    assert '"probe_ok"' in capsys.readouterr().out


def test_the_contract_provisions_every_topic_the_tick_writes() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    published = set(contract["event_bus"]["publish_topics"])

    assert {
        TOPICS.request,
        TOPICS.completed,
        TOPICS.failed,
        TOPICS.state,
        TOPICS.lease,
    } <= published
    assert contract["event_bus"]["subscribe_topics"] == []
