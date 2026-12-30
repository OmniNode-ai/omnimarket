# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28681 AC2: the plugin that registers the decision is the exemplar's lifecycle.

The substitution list beside this file names every difference from the exemplar
plugin. One test compares the two classes' statements after applying it; the
others ask a real container what the plugin registered, and each outcome.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig
from omnibase_infra.runtime.models.model_security_config import ModelSecurityConfig
from omnibase_infra.runtime.protocol_domain_plugin import RegistryDomainPlugin

from omnimarket.nodes.node_projection_request_noop_compute.handlers.handler_projection_request_noop_compute import (
    HandlerProjectionRequestNoopCompute,
    PluginProjectionRequestNoop,
)
from omnimarket.protocols.protocol_projection_request_noop import (
    ProtocolProjectionRequestNoop,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_LIST = json.loads(
    (Path(__file__).parent / "examples" / "plugin_substitution.json").read_text(
        encoding="utf-8"
    )
)
_METHODS = (
    "should_activate",
    "initialize",
    "wire_handlers",
    "wire_dispatchers",
    "start_consumers",
    "shutdown",
)


def _methods(path: str, name: str) -> dict[str, ast.stmt]:
    tree = ast.parse((_ROOT / path).read_text(encoding="utf-8"))
    (found,) = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == name
    ]
    return {
        node.name: node
        for node in found.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


class _Substituted(ast.NodeTransformer):
    """The exemplar's statements as the list says they read for this provider."""

    _gone = {
        key: value + _LIST["no_clock"].get(key, [])
        for key, value in _LIST["no_resource"].items()
    }
    _protocol = _LIST["protocol"]
    _instance = _LIST["handler"]["exemplar_instance"]
    _handler = _LIST["handler"]["target_class"]

    def visit_Assign(self, node: ast.Assign) -> Any:
        if ast.unparse(node.targets[0]) in self._gone["dropped_assignments"]:
            return None
        return self.generic_visit(node)

    def visit_If(self, node: ast.If) -> Any:
        if ast.unparse(node.test) in self._gone["dropped_branches"]:
            return None
        return self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> Any:
        if ast.unparse(node) == f"type({self._instance})":
            return ast.Name(self._handler, ast.Load())
        node.keywords = [
            word
            for word in node.keywords
            if word.arg not in self._gone["dropped_keywords"]
        ]
        if getattr(node.func, "attr", "") == "register_instance":
            node.args = [
                ast.Name(self._protocol["registration_key"], ast.Load()),
                ast.Name(_LIST["handler"]["built_before_try"], ast.Load()),
            ]
            return node
        return self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> Any:
        # The one difference in order: the provider is built before the try, so
        # that a provider that cannot be built raises as itself.
        built = ast.Assign(
            [ast.Name(_LIST["handler"]["built_before_try"], ast.Store())],
            ast.Call(ast.Name(self._handler, ast.Load()), [], []),
            lineno=node.lineno,
        )
        return [built, self.generic_visit(node)]

    def visit_Name(self, node: ast.Name) -> Any:
        if node.id == self._protocol["exemplar"]:
            node.id = self._protocol["target"]
        return node

    def visit_Constant(self, node: ast.Constant) -> Any:
        if isinstance(node.value, str):
            node.value = _LIST["texts"].get(
                node.value,
                node.value.replace(
                    self._protocol["exemplar"], self._protocol["target"]
                ),
            )
        return node


def _statements(node: ast.stmt) -> str:
    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    body = node.body
    first = body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        body = body[1:]
    return "\n".join(ast.unparse(statement) for statement in body)


@pytest.mark.parametrize("method", _METHODS)
def test_each_lifecycle_method_is_the_exemplars_after_the_substitution(
    method: str,
) -> None:
    exemplar = _methods(_LIST["exemplar"]["path"], _LIST["exemplar"]["class"])
    target = _methods(_LIST["target"]["path"], _LIST["target"]["class"])
    wanted = _Substituted().visit(exemplar[method])
    assert _statements(target[method]) == _statements(wanted)


def test_the_plugin_has_no_method_the_exemplar_lacks() -> None:
    exemplar = _methods(_LIST["exemplar"]["path"], _LIST["exemplar"]["class"])
    target = _methods(_LIST["target"]["path"], _LIST["target"]["class"])
    assert set(exemplar) - set(target) == set(_LIST["no_resource"]["dropped_methods"])
    assert set(target) <= set(exemplar)


def _config(container: ModelONEXContainer) -> ModelDomainPluginConfig:
    return ModelDomainPluginConfig(
        container=container,
        event_bus=None,
        correlation_id=uuid4(),
        input_topic="",
        output_topic="",
        consumer_group="",
    )


def test_the_container_answers_for_the_protocol_with_the_handler() -> None:
    container = ModelONEXContainer(enable_service_registry=True)
    result = asyncio.run(
        PluginProjectionRequestNoop().wire_handlers(_config(container))
    )
    assert result.success
    assert result.services_registered == ["ProtocolProjectionRequestNoop"]
    interface: type = ProtocolProjectionRequestNoop
    found: object = container.get_service(interface)
    assert isinstance(found, HandlerProjectionRequestNoopCompute)


def test_without_a_registry_the_registration_is_skipped() -> None:
    plugin = PluginProjectionRequestNoop()
    config: Any = SimpleNamespace(
        container=SimpleNamespace(service_registry=None), correlation_id=uuid4()
    )
    result = asyncio.run(plugin.wire_handlers(config))
    assert (result.success, result.message) == (
        True,
        "Plugin projection_request_noop skipped: ServiceRegistry not available",
    )
    assert result.services_registered == []


def test_a_registration_that_raises_is_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = ModelONEXContainer(enable_service_registry=True)
    registry = container.service_registry
    assert registry is not None

    async def refuse(*_args: object) -> None:
        raise RuntimeError("registry refused")

    monkeypatch.setattr(type(registry), "register_instance", refuse)
    result = asyncio.run(
        PluginProjectionRequestNoop().wire_handlers(_config(container))
    )
    assert not result.success
    assert result.error_message == "registry refused"


def test_it_activates_and_has_no_dispatchers_consumers_or_resources() -> None:
    plugin = PluginProjectionRequestNoop()
    config = _config(ModelONEXContainer(enable_service_registry=True))
    assert plugin.should_activate(config) is True
    for step in (plugin.initialize, plugin.shutdown):
        result = asyncio.run(step(config))
        assert result.success
        assert result.resources_created == []
    for step in (plugin.wire_dispatchers, plugin.start_consumers):
        result = asyncio.run(step(config))
        assert result.success
        assert "skipped: provider-only plugin" in result.message
        assert result.services_registered == []


@pytest.mark.asyncio
async def test_discovery_registers_one_request_noop_handler_during_wiring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-28783: exercise the installed entry point and observe each wiring boundary."""
    monkeypatch.setenv("ONEX_ACTIVE_RUNTIME_PACKAGES", "omnimarket")
    plugins = RegistryDomainPlugin()
    # Limit discovery to this provider without replacing entry points or the loader.
    report = plugins.discover_from_entry_points(
        security_config=ModelSecurityConfig(
            allow_third_party_plugins=True,
            allowed_plugin_namespaces=(PluginProjectionRequestNoop.__module__,),
        ),
        strict=True,
    )
    name = "projection_request_noop"
    assert [
        (entry.entry_point_name, entry.status)
        for entry in report.entries
        if entry.entry_point_name == name or entry.plugin_id == name
    ] == [(name, "accepted")]
    plugin: object = plugins.get(name)
    assert type(plugin) is PluginProjectionRequestNoop

    container = ModelONEXContainer(enable_service_registry=True)
    config = _config(container)
    registry = container.service_registry
    interface: type = ProtocolProjectionRequestNoop
    assert plugin.should_activate(config)
    assert (await plugin.initialize(config)).success
    assert await registry.resolve_all_services(interface) == []

    assert (await plugin.wire_handlers(config)).success
    handlers: list[object] = await registry.resolve_all_services(interface)
    assert [type(handler) for handler in handlers] == [
        HandlerProjectionRequestNoopCompute
    ]
    assert await container.get_service_async(interface) is handlers[0]

    assert (await plugin.wire_dispatchers(config)).success
    assert (await plugin.start_consumers(config)).success
    assert await registry.resolve_all_services(interface) == handlers
    assert (await plugin.shutdown(config)).success
