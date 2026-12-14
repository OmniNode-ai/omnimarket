# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26698: the worker brief generator, through the contract and the in-memory bus.

Golden chain dispatches a request through RuntimeLocal; error chain refuses a malformed head before
any brief. Exemplar: the exemplar admission compute node's golden chain test.
"""

from __future__ import annotations

import hashlib
import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from pydantic import ValidationError

import omnimarket.nodes.node_lane_work_worker_brief_compute as node_package
from omnimarket.nodes.node_lane_work_worker_brief_compute.handlers.handler_lane_work_worker_brief import (
    HandlerLaneWorkWorkerBrief,
    load_worker_brief_overlay,
)
from omnimarket.nodes.node_lane_work_worker_brief_compute.models.model_worker_brief_request import (
    ModelWorkerBriefRequest,
)
from omnimarket.nodes.node_lane_work_worker_brief_compute.models.model_worker_brief_result import (
    ModelWorkerBriefResult,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent
COMMAND_TOPIC = "onex.cmd.omnimarket.lane-work-worker-brief-requested.v1"
TERMINAL_TOPIC = "onex.evt.omnimarket.lane-work-worker-brief-built.v1"
HEAD = "a" * 40
HANDLER = HandlerLaneWorkWorkerBrief()


def request(**overrides: Any) -> dict[str, Any]:
    return {
        "workflow_id": "OmniNode-ai-omnimarket-7300-1",
        "owner": "OmniNode-ai",
        "repo": "omnimarket",
        "pr_number": 7300,
        "ticket": "OMN-26698",
        "head_sha": HEAD,
        "check_name": "tests",
        "verdict_event": "log_read",
        "verdict_class": None,
        "log_excerpt": "FAILED tests/unit/test_x.py::test_y - AssertionError",
        "worker_lane": "worker-1",
        **overrides,
    }


def build(**overrides: Any) -> ModelWorkerBriefResult:
    return HANDLER.handle(ModelWorkerBriefRequest.model_validate(request(**overrides)))


def test_contract_declares_topics_models_handler_acl_and_profile() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    assert contract["runtime_dispatch"]["command_topic"] == COMMAND_TOPIC
    assert contract["terminal_event"] == TERMINAL_TOPIC
    assert contract["event_bus"]["subscribe_topics"] == [COMMAND_TOPIC]
    assert contract["event_bus"]["publish_topics"] == [TERMINAL_TOPIC]
    assert contract["runtime_profiles"] == ["main"]
    grants = {
        (g["name"], g["operation"])
        for entry in contract["broker_acl_grants"]
        for g in entry["grants"]
    }
    assert (COMMAND_TOPIC, "READ") in grants
    assert (TERMINAL_TOPIC, "WRITE") in grants
    assert contract["handler"]["class"] == "HandlerLaneWorkWorkerBrief"
    registered = {e.name for e in entry_points(group="onex.nodes")}
    assert "node_lane_work_worker_brief_compute" in registered


def test_brief_carries_the_red_the_verdict_and_every_standing_rule() -> None:
    result = build()
    text = result.brief_text
    for fact in ("OmniNode-ai/omnimarket#7300", "OMN-26698", HEAD, "tests", "log_read"):
        assert fact in text
    assert "AssertionError" in text
    overlay = load_worker_brief_overlay()
    for rule in overlay.standing_rules:
        assert rule.text in text
    assert result.rule_ids == tuple(r.id for r in overlay.standing_rules)
    assert result.brief_sha256 == hashlib.sha256(text.encode()).hexdigest()
    assert result.brief_file_name.endswith(".worker-brief.md")
    assert ":" not in result.brief_file_name


def test_task_line_follows_the_verdict_and_falls_back_to_default() -> None:
    overlay = load_worker_brief_overlay()
    assert build(verdict_event="cause_unknown").task_source == "cause_unknown"
    assert (
        overlay.task_by_verdict["cause_unknown"]
        in build(verdict_event="cause_unknown").brief_text
    )
    unknown = build(verdict_event="no_such_event")
    assert unknown.task_source == "default"
    assert overlay.default_task in unknown.brief_text


def test_log_excerpt_is_cut_to_the_overlay_limit_from_the_end() -> None:
    limit = load_worker_brief_overlay().log_excerpt_limit
    excerpt = "HEAD-OF-LOG" + "x" * (limit + 50) + "TAIL-OF-LOG"
    text = build(log_excerpt=excerpt).brief_text
    assert "TAIL-OF-LOG" in text
    assert "HEAD-OF-LOG" not in text


def test_brief_without_log_or_ticket_has_no_log_section() -> None:
    text = build(log_excerpt=None, ticket=None).brief_text
    assert "## Log excerpt" not in text
    assert "Ticket: none." in text


def test_same_request_gives_the_same_brief() -> None:
    assert build() == build()


def test_no_host_path_or_sha_literal_in_the_handler_source() -> None:
    source = (NODE_DIR / "handlers" / "handler_lane_work_worker_brief.py").read_text()
    assert "/data/" not in source
    assert "/home/" not in source
    assert "0" * 40 not in source


@pytest.mark.parametrize(
    "bad",
    [{"head_sha": "abc"}, {"pr_number": 0}, {"ticket": "26698"}, {"extra": 1}],
)
def test_malformed_request_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ModelWorkerBriefRequest.model_validate(request(**bad))


async def _run(tmp_path: Path, payload: dict[str, Any]) -> tuple[RuntimeLocal, Any]:
    input_path = tmp_path / "request.json"
    input_path.write_text(json.dumps(payload))
    runtime = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=input_path,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    return runtime, await runtime.run_async()


@pytest.mark.asyncio
async def test_golden_chain_over_the_bus_builds_the_brief(tmp_path: Path) -> None:
    payload = request()
    runtime, outcome = await _run(tmp_path, payload)
    assert outcome is not EnumWorkflowResult.FAILED
    result = runtime.handler_result
    assert isinstance(result, ModelWorkerBriefResult)
    assert result == HANDLER.handle(ModelWorkerBriefRequest.model_validate(payload))
    assert (
        ModelWorkerBriefResult.model_validate_json(result.model_dump_json()) == result
    )


@pytest.mark.asyncio
async def test_error_chain_over_the_bus_fails_without_a_brief(tmp_path: Path) -> None:
    runtime, outcome = await _run(tmp_path, request(head_sha="abc"))
    assert outcome is EnumWorkflowResult.FAILED
    assert runtime.handler_result is None
