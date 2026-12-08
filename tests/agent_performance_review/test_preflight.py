# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the platform premises for local Agent Performance Review nodes."""

from __future__ import annotations

import subprocess
import sys
from importlib.resources import files
from pathlib import Path
from pydoc import locate
from typing import get_type_hints

import pytest
import yaml
from omnibase_core.contracts.contract_loader import load_contract
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.contracts.model_contract_mcp_config import (
    ModelContractMcpConfig,
)
from omnibase_core.models.contracts.subcontracts.model_protocol_dependency import (
    ModelProtocolDependency,
)
from omnibase_core.resolution import resolve_protocol_dependencies
from omnibase_core.utils.util_run_coro_sync import run_coro_sync
from pre_commit.clientlib import load_config
from pre_commit.commands.run import filter_by_include_exclude

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_command import (
    HandlerFloorFillCommand,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorLedger,
    ProtocolFloorPool,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.scripted_ports import (
    ScriptedLedger,
    ScriptedPool,
)
from omnimarket.nodes.node_floor_fill_orchestrator.tests.support import harness

_FLOOR_CONTRACT = files("omnimarket.nodes.node_floor_fill_orchestrator").joinpath(
    "contract.yaml"
)


@pytest.mark.unit
def test_apr_handlers_are_covered_by_repository_hooks() -> None:
    config = load_config(
        str(Path(__file__).resolve().parents[2] / ".pre-commit-config.yaml")
    )
    hooks = {hook["id"]: hook for repo in config["repos"] for hook in repo["hooks"]}
    nodes = "src/omnimarket/nodes"
    handlers = {
        f"{nodes}/node_agent_performance_review_{operation}_{kind}/handlers/"
        f"handler_agent_performance_review_{operation}.py"
        for operation, kind in (
            ("start", "orchestrator"),
            ("finish", "orchestrator"),
            ("store", "effect"),
            ("form", "effect"),
        )
    }
    # A handler already covered before APR and a non-Python file in an APR node.
    handlers.add(
        f"{nodes}/node_floor_fill_orchestrator/handlers/handler_floor_fill_command.py"
    )
    contract = f"{nodes}/node_agent_performance_review_store_effect/contract.yaml"
    candidates = tuple(
        filter_by_include_exclude(
            handlers | {contract}, config["files"], config["exclude"]
        )
    )
    for hook_id in ("canonical-handler-shape-ratchet", "check-binding-conformance"):
        hook = hooks[hook_id]
        selected = set(
            filter_by_include_exclude(
                candidates, hook["files"], hook.get("exclude", "^$")
            )
        )
        assert selected == handlers, hook_id


@pytest.mark.unit
def test_contract_loading(tmp_path: Path) -> None:
    contract = yaml.safe_load(_FLOOR_CONTRACT.read_text(encoding="utf-8"))
    # Keep the real typed handler but give the fixture its own routed operation.
    command = "onex.cmd.omnimarket.agent-performance-review-start-requested.v1"
    completed = "onex.evt.omnimarket.agent-performance-review-start-completed.v1"
    failed = "onex.evt.omnimarket.agent-performance-review-start-failed.v1"
    contract["metadata"].pop("transport_type", None)
    contract["runtime_dispatch"] = {
        "command_topic": command,
        "terminal_events": {"success": completed, "failure": failed},
    }
    contract["event_bus"] = {
        "subscribe_topics": [command],
        "publish_topics": [completed, failed],
    }
    contract["terminal_event"] = completed
    contract["published_events"] = [
        {"event_type": "TaskStartCompleted", "topic": completed},
        {"event_type": "TaskStartFailed", "topic": failed},
    ]
    contract["mcp"] = {
        "expose": False,
        "tools": [
            {
                "tool_name": "start_task",
                "description": "Record the task for a local review.",
                "timeout_seconds": 30,
                "input_model": contract["handler"]["input_model"],
                "output_model": contract["handler"]["output_model"],
                "command_topic": command,
                "completed_topic": completed,
                "failed_topic": failed,
                "access_class": "write",
            }
        ],
    }
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract), encoding="utf-8")

    loaded = load_contract(path)
    handler = loaded["handler"]
    assert locate(f"{handler['module']}.{handler['class']}") is HandlerFloorFillCommand
    hints = get_type_hints(HandlerFloorFillCommand.handle)
    assert hints["request"] is locate(handler["input_model"])
    assert hints["return"] is locate(handler["output_model"])
    assert loaded["mcp"]["expose"] is False
    mcp = ModelContractMcpConfig.model_validate(loaded["mcp"])
    assert mcp.expose is False
    assert mcp.model_dump() == contract["mcp"]
    (tool,) = mcp.tools
    bus = loaded["event_bus"]
    dispatch = loaded["runtime_dispatch"]
    assert tool.command_topic == dispatch["command_topic"]
    assert tool.command_topic in bus["subscribe_topics"]
    assert (
        tool.completed_topic
        == dispatch["terminal_events"]["success"]
        == loaded["terminal_event"]
    )
    assert tool.failed_topic == dispatch["terminal_events"]["failure"]
    reply_topics = {tool.completed_topic, tool.failed_topic}
    assert reply_topics.issubset(bus["publish_topics"])
    assert reply_topics.issubset(item["topic"] for item in loaded["published_events"])


@pytest.mark.unit
def test_quiet_startup() -> None:
    # Install the hook before importing either CLI. Also report attempts on
    # stderr so a library catching the exception cannot conceal an attempt.
    audit = """
import sys

def audit(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "subprocess.Popen"}:
        print("forbidden startup event: " + event, file=sys.stderr, flush=True)
        raise RuntimeError(event)

sys.addaudithook(audit)
"""
    commands = {
        "onex": """
import runpy
sys.argv = sys.argv[1:] + ["--help"]
runpy.run_path(sys.argv[0], run_name="__main__")
""",
        "empty Click group": """
import click
click.Group(name="empty").main(args=["--help"], prog_name="empty")
""",
    }
    for name, entry in commands.items():
        args = [sys.executable, "-c", audit + entry]
        if name == "onex":
            args.append(str(Path(sys.executable).with_name("onex")))
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=60, check=False
        )
        assert "forbidden startup event:" not in result.stderr, (name, result.stderr)
        assert result.returncode == 0, (name, result.stderr)
        assert "Usage:" in result.stdout, (name, result.stdout)


@pytest.mark.unit
def test_dependency_resolution(tmp_path: Path) -> None:
    contract = yaml.safe_load(_FLOOR_CONTRACT.read_text(encoding="utf-8"))
    contract["protocol_dependencies"] = [
        dep
        for dep in contract["protocol_dependencies"]
        if dep["bind_as"] in {"pool", "ledger"}
    ]
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract), encoding="utf-8")
    loaded = load_contract(path)
    dependencies = [
        ModelProtocolDependency.model_validate(dep)
        for dep in loaded["protocol_dependencies"]
    ]
    pool = ScriptedPool(2)
    ledger = ScriptedLedger()
    container = ModelONEXContainer()
    try:
        registry = container.service_registry
        run_coro_sync(registry.register_instance(ProtocolFloorPool, pool))
        run_coro_sync(registry.register_instance(ProtocolFloorLedger, ledger))
        resolved = resolve_protocol_dependencies(dependencies, container)
        assert resolved == {"pool": pool, "ledger": ledger}
        floor = harness(**resolved)
        handler = HandlerFloorFillCommand(
            config=floor.config, orchestrator=floor.orchestrator(), runner=floor.starter
        )
        hints = get_type_hints(handler.handle)
        assert hints["request"] is locate(loaded["handler"]["input_model"])
        assert hints["return"] is locate(loaded["handler"]["output_model"])
    finally:
        container.close()
