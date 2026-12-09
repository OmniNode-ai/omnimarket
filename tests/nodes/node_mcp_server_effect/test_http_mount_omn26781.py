# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The MCP server node declares its /mcp mount and the runtime reads it (OMN-26781).

Measured on a pre-PR slot: the runtime answered 404 on POST /mcp tools/list because the
contract carried no ``http_mount`` block, so the runtime mounted nothing for the node.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.handlers.http_mount.asgi_mounts import AsgiMounts
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from starlette.datastructures import Headers

from omnimarket.nodes.node_mcp_server_effect.handlers import http_app
from omnimarket.nodes.node_mcp_server_effect.handlers.overlay_source_store import (
    StoreAllowListSource,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpRegistryRow,
    ModelMcpToolEntry,
)

NODE = Path(http_app.__file__).parents[1]
CONTRACT = NODE / "contract.yaml"
FACTORY = "omnimarket.nodes.node_mcp_server_effect.handlers.http_app:create_mounted_app"


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_contract_declares_the_mcp_mount() -> None:
    assert _contract()["http_mount"] == {"factory": FACTORY, "path_prefix": "/mcp"}


def test_runtime_reads_the_mcp_mount_from_the_contract() -> None:
    manifest = discover_contracts_from_paths([CONTRACT])
    assert manifest.total_errors == 0
    mounts = AsgiMounts.declared(manifest.contracts)
    assert [(m.factory, m.path_prefix) for m in mounts] == [(FACTORY, "/mcp")]


def test_mount_factory_resolves_to_a_no_argument_callable() -> None:
    module, _, attribute = FACTORY.partition(":")
    factory = getattr(importlib.import_module(module), attribute)
    assert factory is http_app.create_mounted_app


def test_contract_declares_the_mount_auth_and_dependency_settings() -> None:
    config = _contract()["config"]
    assert isinstance(config, dict)
    mount = config["mount"]
    assert mount["path"] == "/mcp"
    for key in ("allowed_hosts_env", "allowed_origins_env", "credentials_env"):
        assert str(mount[key]).startswith("ONEX_MCP_")


# ---- the hooks the factory hands the transport -------------------------------------


def _row(
    name: str, state: EnumMcpRegistrationState, expose: bool
) -> ModelMcpRegistryRow:
    return ModelMcpRegistryRow(
        node_name=f"node_{name}",
        state=state,
        expose=expose,
        tools=(
            ModelMcpToolEntry(
                tool_name=name,
                description=f"{name} tool",
                timeout_seconds=5,
                input_model="m.In",
                output_model="m.Out",
                command_topic="onex.cmd.x.v1",
                completed_topic="onex.evt.x-done.v1",
                failed_topic="onex.evt.x-failed.v1",
            ),
        ),
    )


class _Reader:
    def read_registrations(self) -> Sequence[ModelMcpRegistryRow]:
        return (
            _row("delegate", EnumMcpRegistrationState.ACTIVE, True),
            _row("hidden", EnumMcpRegistrationState.ACTIVE, False),
            _row("stale", EnumMcpRegistrationState.LIVENESS_EXPIRED, True),
        )


class _EmptyStore:
    async def read_current(self, overlay_id: str) -> None:
        return None


# The store answers and holds no allow list: the contract's settings default applies.
DEFAULT_ALLOW_LIST = StoreAllowListSource(lambda: _EmptyStore())  # type: ignore[arg-type, return-value]

KEY = "fixture-key"
AGENT = uuid4()
TENANT = uuid4()
CREDENTIAL = uuid4()


def _credentials(tool_names: list[str] | None = None) -> str:
    entry: dict[str, object] = {
        "sha256": hashlib.sha256(KEY.encode()).hexdigest(),
        "credential_id": str(CREDENTIAL),
        "tenant_id": str(TENANT),
        "agent_id": str(AGENT),
    }
    if tool_names is not None:
        entry["tool_names"] = tool_names
    return json.dumps([entry])


async def test_authenticate_resolves_a_known_bearer_to_its_principal() -> None:
    hooks = http_app.build_hooks(
        _Reader(),
        http_app.load_credentials(_credentials()),
        allow_list=DEFAULT_ALLOW_LIST,
    )
    principal = await hooks.authenticate(Headers({"authorization": f"Bearer {KEY}"}))
    assert principal is not None
    assert (principal.credential_id, principal.tenant_id, principal.agent_id) == (
        CREDENTIAL,
        TENANT,
        AGENT,
    )


@pytest.mark.parametrize("header", ["Bearer wrong", "", "Basic fixture-key"])
async def test_authenticate_refuses_an_unknown_or_missing_credential(
    header: str,
) -> None:
    hooks = http_app.build_hooks(
        _Reader(),
        http_app.load_credentials(_credentials()),
        allow_list=DEFAULT_ALLOW_LIST,
    )
    assert await hooks.authenticate(Headers({"authorization": header})) is None


def test_no_credentials_configured_refuses_every_caller() -> None:
    assert http_app.load_credentials(None) == ()
    assert http_app.load_credentials("") == ()


async def test_list_tools_returns_only_exposed_active_allowed_tools() -> None:
    hooks = http_app.build_hooks(
        _Reader(),
        http_app.load_credentials(_credentials()),
        allow_list=DEFAULT_ALLOW_LIST,
    )
    principal = await hooks.authenticate(Headers({"authorization": f"Bearer {KEY}"}))
    assert principal is not None
    names = [tool.tool_name for tool in hooks.list_listings(principal)]
    assert names == ["delegate"]


async def test_grant_narrows_the_list_per_credential() -> None:
    hooks = http_app.build_hooks(
        _Reader(),
        http_app.load_credentials(_credentials(tool_names=["other"])),
        allow_list=DEFAULT_ALLOW_LIST,
    )
    principal = await hooks.authenticate(Headers({"authorization": f"Bearer {KEY}"}))
    assert principal is not None
    assert hooks.list_listings(principal) == ()


def test_the_mount_factory_builds_against_the_infra_the_runtime_ships() -> None:
    """Runtime boot called the factory and died on a module infra had renamed (OMN-26781).

    No hook here is faked: the factory loads infra's transport, route and principal
    modules and core's tool-entry model by name, exactly as the runtime image does.
    """
    mount = http_app.packaged_contract_value(http_app.PACKAGE, "config", "mount")
    app = http_app.build_mounted_app(
        environ={
            mount["credentials_env"]: _credentials(),
            mount["allowed_hosts_env"]: "localhost",
        },
        reader=_Reader(),
    )
    assert callable(app)


async def test_the_runtime_factory_builds_off_the_event_loop_on_lifespan_startup() -> (
    None
):
    mount = http_app.packaged_contract_value(http_app.PACKAGE, "config", "mount")
    app = http_app.create_mounted_app(
        environ={
            mount["credentials_env"]: _credentials(),
            mount["allowed_hosts_env"]: "localhost",
        },
        reader=_Reader(),
    )
    inbox: list[dict[str, str]] = [{"type": "lifespan.startup"}]
    sent: list[dict[str, str]] = []

    async def receive() -> dict[str, str]:
        if inbox:
            return inbox.pop(0)
        return {"type": "lifespan.shutdown"}

    async def send(message: dict[str, str]) -> None:
        sent.append(message)

    await app({"type": "lifespan", "state": {}}, receive, send)
    assert next(m["type"] for m in sent) == "lifespan.startup.complete"
