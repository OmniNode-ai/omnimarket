import asyncio
from unittest.mock import AsyncMock

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from pydantic import BaseModel

from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpRegistryRow,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import McpServerRefusalError
from omnimarket.nodes.node_mcp_server_effect.runtime_local_mcp import (
    LocalBusDispatcher,
    LocalToolAdmission,
)


class Request(BaseModel):
    value: str


class Response(BaseModel):
    value: str


class Handler:
    def handle(self, request):
        return Response(value=request.value + "!")


def contract(name="tool", expose=True, timeout=2):
    return {
        "node_name": "example",
        "mcp": {
            "expose": expose,
            "tools": [
                {
                    "tool_name": name,
                    "description": "test",
                    "timeout_seconds": timeout,
                    "input_model": f"{__name__}.Request",
                    "output_model": f"{__name__}.Response",
                    "command_topic": "onex.cmd.test.call.v1",
                    "completed_topic": "onex.evt.test.completed.v1",
                    "failed_topic": "onex.evt.test.failed.v1",
                    "access_class": "read",
                }
            ],
        },
    }


def registry_for(
    handler, *, expose=True, active=True, allowed=frozenset({"tool"}), timeout=2
):
    row = ModelMcpRegistryRow(
        node_name="example",
        state=EnumMcpRegistrationState.ACTIVE
        if active
        else EnumMcpRegistrationState.REJECTED,
        expose=expose,
        tools=contract(timeout=timeout)["mcp"]["tools"],
    )

    class Reader:
        def read_registrations(self):
            return [row]

    return LocalToolAdmission(Reader(), {"example": handler}, set(allowed))


@pytest.mark.asyncio
async def test_registry_gates_and_correlated_bus_calls():
    registry = registry_for(Handler())
    assert [t.name for t in registry.list_tools()] == ["tool"]
    assert (
        registry.list_tools()[0].input_schema["properties"]["value"]["type"] == "string"
    )
    dispatcher = LocalBusDispatcher(registry)
    assert isinstance(dispatcher.bus, EventBusInmemory)
    try:
        results = await asyncio.gather(
            dispatcher.call("tool", {"value": "a"}),
            dispatcher.call("tool", {"value": "b"}),
        )
        assert results == [
            {"ok": True, "payload": {"value": "a!"}},
            {"ok": True, "payload": {"value": "b!"}},
        ]
        with pytest.raises(McpServerRefusalError, match="tool_not_listed"):
            await dispatcher.call("unlisted", {"value": "x"})
    finally:
        await dispatcher.close()


def test_inactive_disabled_and_denied_never_list():
    assert not registry_for(Handler(), expose=False).list_tools()
    assert not registry_for(Handler(), active=False).list_tools()
    assert not registry_for(Handler(), allowed=frozenset()).list_tools()


@pytest.mark.asyncio
async def test_failure_and_whole_dispatch_deadline():
    class Broken:
        def handle(self, request):
            raise RuntimeError("failure")

    registry = registry_for(Broken())
    dispatcher = LocalBusDispatcher(registry)
    try:
        assert await dispatcher.call("tool", {"value": "x"}) == {
            "ok": False,
            "payload": {"error": "failure"},
        }
    finally:
        await dispatcher.close()


def test_installed_http_transport_checks_credentials_before_reading_registry():
    from starlette.testclient import TestClient

    from omnimarket.nodes.node_mcp_server_effect.handlers import http_app

    class Registry:
        def read_registrations(self):
            pytest.fail("A request without credentials reached the registry")

    mount = http_app.packaged_contract_value(http_app.PACKAGE, "config", "mount")
    app = http_app.create_mounted_app(
        environ={mount["allowed_hosts_env"]: "localhost"}, reader=Registry()
    )
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post("/mcp", json={})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_http_mount_calls_admitted_dispatcher(monkeypatch):
    import types as pytypes
    from uuid import uuid4

    from omnimarket.nodes.node_mcp_server_effect.handlers import http_app
    from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
        EnumMcpRegistrationState,
        ModelMcpOverlay,
        ModelMcpRegistryRow,
    )

    row = ModelMcpRegistryRow(
        node_name="example",
        state=EnumMcpRegistrationState.ACTIVE,
        expose=True,
        tools=contract()["mcp"]["tools"],
    )

    class Reader:
        def read_registrations(self):
            return [row]

    captured = {}

    class Transport:
        @staticmethod
        def create_mounted_app(**kwargs):
            captured.update(kwargs)

            async def mounted_app(scope, _receive, _send):
                assert scope["type"] == "lifespan"

            return mounted_app

    class Entry:
        def __init__(self, **kwargs):
            pass

    class BusRoute:
        def __init__(self, **kwargs):
            pass

    class Dispatcher:
        async def call(self, name, arguments):
            assert name == "tool"
            assert arguments == {"value": "x"}
            return {"ok": True, "payload": {"value": "from bus"}}

    modules = {
        "omnibase_infra.handlers.mcp.transport_streamable_http": pytypes.SimpleNamespace(
            TransportMCPStreamableHttp=Transport
        ),
        "omnibase_infra.handlers.mcp.mcp_tool_bus_route": pytypes.SimpleNamespace(
            McpToolBusRoute=BusRoute
        ),
        "omnibase_infra.models.mcp.model_mcp_principal": pytypes.SimpleNamespace(
            ModelMcpPrincipal=dict
        ),
        "omnibase_core.models.contracts.model_contract_mcp_tool": pytypes.SimpleNamespace(
            ModelContractMcpTool=Entry
        ),
    }
    monkeypatch.setattr(http_app.importlib, "import_module", lambda name: modules[name])
    monkeypatch.setattr(
        http_app,
        "packaged_contract_value",
        lambda *_a: {
            "path": "/mcp",
            "credentials_env": "CREDS",
            "allowed_hosts_env": "HOSTS",
            "allowed_origins_env": "ORIGINS",
        },
    )
    app = http_app.create_mounted_app(
        environ={},
        reader=Reader(),
        dispatcher=Dispatcher(),
        overlay=ModelMcpOverlay(allowed_tools=frozenset({"tool"})),
    )
    assert not captured
    await app({"type": "lifespan"}, AsyncMock(), AsyncMock())
    result = await captured["call_tool"](
        pytypes.SimpleNamespace(credential_id=uuid4()),
        pytypes.SimpleNamespace(name="tool"),
        {"value": "x"},
    )
    assert not result.is_error
    assert "from bus" in result.content[0].text


@pytest.mark.asyncio
async def test_dispatch_timeout_bounds_publish():
    class Slow:
        async def handle(self, request):
            await asyncio.sleep(2)

    registry = registry_for(Slow(), timeout=1)
    dispatcher = LocalBusDispatcher(registry)
    try:
        with pytest.raises(TimeoutError):
            await dispatcher.call("tool", {"value": "x"})
    finally:
        await dispatcher.close()


@pytest.mark.asyncio
async def test_discovery_requires_installed_registration_exposure_and_composition(
    tmp_path, monkeypatch
):
    from importlib import import_module
    from importlib.metadata import PathDistribution

    import yaml

    from omnimarket.nodes.node_mcp_server_effect import runtime_local_mcp as runtime

    packages = (
        "sample_active",
        "sample_disabled",
        "sample_denied",
        "sample_unbound",
        "sample_uninstalled",
    )
    rows = []
    for package in packages:
        folder = tmp_path / package
        folder.mkdir()
        (folder / "__init__.py").write_text("")
        (folder / "models.py").write_text(
            "from pydantic import BaseModel\nclass Request(BaseModel):\n value: str\nclass Response(BaseModel):\n value: str\n"
        )
        (folder / "builder.py").write_text(
            "from .models import Response\nclass Handler:\n def __init__(self, service): self.service=service\n def handle(self, request): return Response(value=self.service.transform(request.value))\ndef build(service): return Handler(service)\n"
        )
        method = "special" if package == "sample_unbound" else "transform"
        (folder / "ports.py").write_text(
            f"from typing import Protocol, runtime_checkable\n@runtime_checkable\nclass Service(Protocol):\n def {method}(self, value: str) -> str: ...\n"
        )
        tool = contract(name=f"{package}_tool")["mcp"]["tools"][0]
        tool.update(
            input_model=f"{package}.models.Request",
            output_model=f"{package}.models.Response",
        )
        data = {
            "name": package,
            "mcp": {"expose": package != "sample_disabled", "tools": [tool]},
            "protocol_dependencies": [
                {
                    "name": "SVC",
                    "protocol": f"{package}.ports:Service",
                    "bind_as": "service",
                    "required": True,
                }
            ],
            "runtime": {"build": f"{package}.builder:build"},
        }
        (folder / "contract.yaml").write_text(yaml.safe_dump(data))
        rows.extend(f"{package}/{p.name},,\n" for p in folder.iterdir())
    info = tmp_path / "sample_dist-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.3\nName: sample-dist\nVersion: 1.0\n"
    )
    (info / "entry_points.txt").write_text(
        "[onex.nodes]\n"
        + "".join(f"{p} = {p}\n" for p in packages if p != "sample_uninstalled")
    )
    (info / "RECORD").write_text("".join(rows))
    monkeypatch.syspath_prepend(str(tmp_path))
    file_reads = 0

    class CountingDistribution(PathDistribution):
        @property
        def files(self):
            nonlocal file_reads
            file_reads += 1
            return super().files

    dist = CountingDistribution(info)
    monkeypatch.setattr(
        runtime, "entry_points", lambda *, group: dist.entry_points.select(group=group)
    )

    class Service:
        def transform(self, value):
            return value + "-bound"

    service_type = import_module("sample_active.ports").Service
    registry = LocalToolAdmission.from_installed(
        {service_type: Service()},
        {
            "sample_active_tool",
            "sample_disabled_tool",
            "sample_unbound_tool",
            "sample_uninstalled_tool",
        },
    )
    assert file_reads == 1
    assert [entry.name for entry in registry.list_tools()] == ["sample_active_tool"]
    dispatcher = LocalBusDispatcher(registry)
    try:
        assert await dispatcher.call("sample_active_tool", {"value": "ok"}) == {
            "ok": True,
            "payload": {"value": "ok-bound"},
        }
        with pytest.raises(McpServerRefusalError):
            await dispatcher.call("sample_denied_tool", {"value": "x"})
    finally:
        await dispatcher.close()
