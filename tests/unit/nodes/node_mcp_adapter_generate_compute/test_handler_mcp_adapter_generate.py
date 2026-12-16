"""RED-first test: one effect node generated from a sample MCP service description."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_mcp_adapter_generate_compute.handlers.handler_mcp_adapter_generate import (
    HandlerMcpAdapterGenerate,
)
from omnimarket.nodes.node_mcp_adapter_generate_compute.models.model_mcp_adapter_generate_request import (
    ModelMcpAdapterGenerateRequest,
    ModelMcpToolDescriptor,
)

_TOOLS = (
    ModelMcpToolDescriptor(
        name="remember",
        description="Store text in memory.",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    ),
    ModelMcpToolDescriptor(
        name="recall",
        description="Search memory.",
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    ),
    ModelMcpToolDescriptor(
        name="forget",
        description="Delete a dataset.",
        input_schema={"type": "object", "properties": {"dataset": {"type": "string"}}},
    ),
    ModelMcpToolDescriptor(
        name="cognify_status",
        description="Read pipeline status.",
        input_schema={"type": "object", "properties": {}},
    ),
)


def _request() -> ModelMcpAdapterGenerateRequest:
    return ModelMcpAdapterGenerateRequest(
        correlation_id=uuid4(),
        service_name="cognee",
        transport="streamable_http",
        command_topic_prefix="onex.cmd.omnimarket.",
        event_topic_prefix="onex.evt.omnimarket.",
        tools=_TOOLS,
        access_classes={
            "recall": "read",
            "cognify_status": "read",
            "remember": "write",
        },
    )


def _files() -> dict[str, str]:
    result = HandlerMcpAdapterGenerate().handle(_request())
    assert result.node_name == "node_cognee_mcp_streamable_http_effect"
    return {f.path: f.content for f in result.files}


def test_generates_one_effect_node_package() -> None:
    files = _files()
    assert {
        "contract.yaml",
        "metadata.yaml",
        "__init__.py",
        "models/model_cognee_mcp_streamable_http_request.py",
        "models/model_cognee_mcp_streamable_http_result.py",
        "handlers/handler_cognee_mcp_streamable_http.py",
    } <= set(files)


def test_contract_declares_the_adapter_block() -> None:
    contract = yaml.safe_load(_files()["contract.yaml"])
    assert contract["node_type"] == "effect"
    block = contract["mcp_adapter"]
    assert block["transport"] == "streamable_http"
    by_name = {t["upstream_name"]: t for t in block["tools"]}
    assert set(by_name) == {"remember", "recall", "forget", "cognify_status"}
    assert by_name["recall"]["access_class"] == "read"
    assert by_name["remember"]["access_class"] == "write"
    # no evidence of safety means the most restrictive class
    assert by_name["forget"]["access_class"] == "destructive"
    assert by_name["recall"]["input_schema"]["required"] == ["query"]
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.cognee-mcp-streamable-http-start.v1"
    ]


def test_generated_python_parses_and_uses_canonical_handle_signature() -> None:
    files = _files()
    handler = files["handlers/handler_cognee_mcp_streamable_http.py"]
    tree = ast.parse(handler)
    handle = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "handle"
    )
    assert [a.arg for a in handle.args.args] == ["self", "request"]
    for path, content in files.items():
        if path.endswith(".py"):
            ast.parse(content)


def test_output_is_deterministic_and_free_of_the_banned_word() -> None:
    first, second = _files(), _files()
    assert first == second
    banned = "part" + "ner"
    for path, content in first.items():
        assert banned not in path.lower()
        assert banned not in content.lower()


def test_generated_handler_refuses_unlisted_tool_and_calls_listed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "generated_adapter_pkg"
    for path, content in _files().items():
        if path.endswith(".py") and path != "__init__.py":
            target = package / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
    (package / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module(
        "generated_adapter_pkg.handlers.handler_cognee_mcp_streamable_http"
    )
    requests = importlib.import_module(
        "generated_adapter_pkg.models.model_cognee_mcp_streamable_http_request"
    )

    class _Transport:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def call_tool(self, name: str, arguments: dict[str, object]) -> tuple[str, ...]:
            self.calls.append(name)
            return ("done",)

    transport = _Transport()
    handler = module.HandlerCogneeMcpStreamableHttp(transport)
    refused = handler.handle(
        requests.ModelCogneeMcpStreamableHttpRequest(tool="drop_all")
    )
    assert refused.is_error is True
    assert transport.calls == []
    ok = handler.handle(
        requests.ModelCogneeMcpStreamableHttpRequest(
            tool="recall", arguments={"query": "x"}
        )
    )
    assert ok.content == ("done",)
    assert transport.calls == ["recall"]


def test_generator_contract_declares_the_adapter_block() -> None:
    path = Path(__file__).resolve().parents[4] / (
        "src/omnimarket/nodes/node_mcp_adapter_generate_compute/contract.yaml"
    )
    contract = yaml.safe_load(path.read_text())
    assert contract["node_type"] == "compute"
    assert set(contract["mcp_adapter"]) == {"service", "transport", "tools"}


def test_generator_contract_publishes_the_completed_terminal_event() -> None:
    contract = yaml.safe_load(
        Path(
            "src/omnimarket/nodes/node_mcp_adapter_generate_compute/contract.yaml"
        ).read_text()
    )
    completed = "onex.evt.omnimarket.mcp-adapter-generate-completed.v1"
    assert contract["terminal_event"] == completed
    assert contract["event_bus"]["publish_topics"] == [completed]
