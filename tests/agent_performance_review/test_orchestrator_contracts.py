# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The APR tools have separate routes and require an explicit local allowlist."""

from pathlib import Path
from typing import Any

import pytest
from omnibase_core.constants.constants_runtime_profiles import (
    REGISTERED_RUNTIME_PROFILES,
)
from omnibase_core.contracts.contract_loader import load_contract
from omnibase_core.models.contracts.model_contract_mcp_config import (
    ModelContractMcpConfig,
)
from omnibase_core.models.contracts.subcontracts.model_protocol_dependency import (
    ModelProtocolDependency,
)

from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.handlers.handler_local_finish_task import (
    HandlerLocalFinishTask,
)
from omnimarket.nodes.node_agent_performance_review_start_orchestrator.handlers.handler_local_start_task import (
    HandlerLocalStartTask,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.parametrize("operation", ["start", "finish"]),
]


@pytest.fixture
def contract(operation: str) -> dict[str, Any]:
    nodes = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
    return load_contract(
        nodes
        / f"node_agent_performance_review_{operation}_orchestrator"
        / "contract.yaml"
    )


def test_tool_routes_one_command_and_two_replies(
    operation: str, contract: dict[str, Any]
) -> None:
    mcp = ModelContractMcpConfig.model_validate(contract["mcp"])
    assert mcp.expose is True
    (tool,) = mcp.tools
    assert tool.tool_name == f"{operation}_task"
    assert tool.timeout_seconds * 1000 == contract["descriptor"]["timeout_ms"] == 30_000

    command = f"onex.cmd.omnimarket.agent-performance-review-{operation}-requested.v1"
    completed, failed = {
        "node_agent_performance_review_start_orchestrator": (
            "onex.evt.omnimarket.agent-performance-review-start-completed.v1",
            "onex.evt.omnimarket.agent-performance-review-start-failed.v1",
        ),
        "node_agent_performance_review_finish_orchestrator": (
            "onex.evt.omnimarket.agent-performance-review-finish-completed.v1",
            "onex.evt.omnimarket.agent-performance-review-finish-failed.v1",
        ),
    }[contract["name"]]
    assert (tool.command_topic, tool.completed_topic, tool.failed_topic) == (
        command,
        completed,
        failed,
    )
    assert contract["runtime_dispatch"] == {
        "command_topic": command,
        "terminal_events": {"success": completed, "failure": failed},
    }
    assert contract["event_bus"]["subscribe_topics"] == [command]
    assert sorted(contract["event_bus"]["publish_topics"]) == sorted(
        [completed, failed]
    )
    assert contract["terminal_event"] == completed
    assert set(contract["externally_consumed_topics"]) == {completed, failed}
    assert sorted(
        (e["event_type"], e["topic"]) for e in contract["published_events"]
    ) == [
        (f"Task{operation.capitalize()}Completed", completed),
        (f"Task{operation.capitalize()}Failed", failed),
    ]


def test_tool_handler_and_builder_share_the_planned_models_and_seams(
    operation: str, contract: dict[str, Any]
) -> None:
    name = f"node_agent_performance_review_{operation}_orchestrator"
    module = f"omnimarket.nodes.{name}"
    label = operation.capitalize()
    assert contract["name"] == name
    assert contract["node_type"] == "ORCHESTRATOR_GENERIC"
    assert "effects" in REGISTERED_RUNTIME_PROFILES
    assert contract["runtime_profiles"] == ["effects"]
    assert contract["descriptor"]["runtime_profiles"] == ["effects"]
    assert "handler_routing" not in contract
    handler = contract["handler"]
    handler_type = {"start": HandlerLocalStartTask, "finish": HandlerLocalFinishTask}[
        operation
    ]
    assert handler["module"] == handler_type.__module__
    assert handler["class"] == handler_type.__name__
    assert contract["runtime"]["build"] == (
        f"{module}.runtime_agent_performance_review_{operation}:build_handler"
    )
    request_module = "omnimarket.models.agent_performance_review.model_agent_performance_review_requests"
    result_module = f"{module}.models.model_agent_performance_review_{operation}"
    request_class = f"ModelAgentPerformanceReview{label}Request"
    result_class = f"ModelAgentPerformanceReview{label}Result"
    assert contract["input_model"] == {"module": request_module, "name": request_class}
    assert contract["output_model"] == {"module": result_module, "name": result_class}
    (tool,) = ModelContractMcpConfig.model_validate(contract["mcp"]).tools
    assert (
        tool.input_model
        == handler["input_model"]
        == f"{request_module}.{request_class}"
    )
    assert (
        tool.output_model
        == handler["output_model"]
        == f"{result_module}.{result_class}"
    )

    seams = [
        ModelProtocolDependency.model_validate(d)
        for d in contract["protocol_dependencies"]
    ]
    assert len(seams) == 4
    assert all(dep.required for dep in seams)
    assert {dep.bind_as: dep.protocol for dep in seams} == {
        "store": "omnimarket.protocols.protocol_agent_performance_review_store:ProtocolAgentPerformanceReviewStore",
        "form_host": "omnimarket.protocols.protocol_agent_performance_review_form_host:ProtocolAgentPerformanceReviewFormHost",
        "clock": "omnibase_spi.protocols.core.protocol_clock:ProtocolClock",
        "deadline": "omnimarket.protocols.protocol_call_deadline:ProtocolCallDeadline",
    }
    assert sorted(
        (d["name"], d["dependency_type"], d["required"])
        for d in contract["dependencies"]
    ) == [
        (
            "omnimarket.nodes.node_agent_performance_review_form_effect",
            "internal",
            True,
        ),
        (
            "omnimarket.nodes.node_agent_performance_review_store_effect",
            "internal",
            True,
        ),
    ]
