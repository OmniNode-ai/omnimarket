# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract, the query rules and the caps of the batch pull door, and the runtime's own mount over a real socket."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml
from aiohttp import ClientSession, web
from omnibase_core.container import ModelONEXContainer
from omnibase_infra.handlers.http_mount import AsgiMounts
from omnibase_infra.runtime.auto_wiring import (
    discover_contracts_from_paths,
    filter_manifest_for_runtime_profile,
)

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import UnconfiguredApp
from omnimarket.nodes.node_gateway_batch_pull_effect import asgi
from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import (
    CONTRACT_PATH,
    ModelBatchPullSettings,
)
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    T1,
    T2,
    make_overlay,
    mint,
)
from tests.nodes.node_gateway_batch_pull_effect.fakes import (
    PREFIX,
    attached_bus,
    door,
    plugin_config,
    pull,
)

REPO = Path(__file__).parents[3]


def _contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    return loaded


async def test_golden_chain_gateway_batch_pull_token_to_record_over_a_real_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runtime's chain: discover the contract, resolve its dependencies from the container, mount it, answer a GET."""
    manifest = discover_contracts_from_paths([CONTRACT_PATH])
    assert manifest.total_errors == 0
    effects = filter_manifest_for_runtime_profile(manifest, "effects").manifest
    assert [c.name for c in effects.contracts] == ["node_gateway_batch_pull_effect"]
    monkeypatch.setattr(asgi, "load_caller_rules", lambda _environ: make_overlay())
    monkeypatch.setattr(
        asgi,
        "load_settings",
        lambda _environ: ModelBatchPullSettings.model_validate({}),
    )
    bus = await attached_bus()
    await bus.send(T1, b"run", to="edge-1")
    container = ModelONEXContainer()
    await PluginBusRecordReader().wire_handlers(plugin_config(container, bus.event_bus))
    mounts = AsgiMounts(container)
    server = web.Application(middlewares=[mounts.middleware])
    assert mounts.prepare(effects.contracts, server.router)
    await mounts.start()
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        [(host, port)] = [address[:2] for address in runner.addresses]
        url = f"http://{host}:{port}{PREFIX}"
        headers = {"Authorization": f"Bearer {mint()}"}
        async with ClientSession(headers=headers) as client:
            async with client.get(url, params={"runtime_id": "edge-1"}) as answer:
                assert answer.status == 200
                body = await answer.json()
            assert [r["headers"]["destination"] for r in body["records"]] == ["edge-1"]
            confirm = {"runtime_id": "edge-1", "cursor": body["next_cursor"]}
            async with client.get(url, params=confirm) as answer:
                assert (answer.status, await answer.read()) == (204, b"")
    finally:
        await runner.cleanup()
        await mounts.stop()


def test_contract_declares_the_bus_reader_and_no_client_of_its_own() -> None:
    contract = _contract()
    assert contract["http_mount"]["inject_dependencies"] is True
    [dependency] = contract["dependencies"]
    assert dependency["class_name"] == ProtocolBusRecordReader.__name__
    assert dependency["module"] == ProtocolBusRecordReader.__module__
    for source in CONTRACT_PATH.parent.rglob("*.py"):
        text = source.read_text(encoding="utf-8").lower()
        assert "kafka" not in text, source
        assert "bind_bus_record_reader" not in text, source


def test_contract_reads_only_topics_the_forwarder_takes_from_the_cloud() -> None:
    from omnibase_infra.nodes import node_bus_forwarder_effect

    forwarder = yaml.safe_load(
        Path(str(node_bus_forwarder_effect.__file__))
        .with_name("contract.yaml")
        .read_text(encoding="utf-8")
    )
    inbound = forwarder["config"]["gateway_forwarder"]["mirror_topics"]["inbound"]
    assert set(_contract()["overlay"]["defaults"]["topics"]) <= set(inbound)


def test_contract_settings_are_its_defaults_and_a_stored_key_overrides_one() -> None:
    defaults = _contract()["overlay"]["defaults"]
    assert ModelBatchPullSettings.model_validate({}).model_dump(mode="json") == defaults
    changed = ModelBatchPullSettings.model_validate({"max_wait_s": 3})
    assert (changed.max_wait_s, changed.max_records) == (3, defaults["max_records"])
    with pytest.raises(ValueError, match="tenant prefix"):
        ModelBatchPullSettings.model_validate({"topics": ["tenant-a.x"]})


async def test_mount_without_the_ingest_doors_record_boots_and_answers_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnibase_infra.models.runtime.model_resolved_dependencies import (
        ModelResolvedDependencies,
    )

    def absent(_environ: object) -> None:
        raise NodeOverlayNotFoundError("no record")

    monkeypatch.setattr(asgi, "load_caller_rules", absent)
    app = asgi.create_app(
        ModelResolvedDependencies(protocols={"ProtocolBusRecordReader": object()})
    )
    assert isinstance(app, UnconfiguredApp)
    answer = await pull(app)
    assert (answer.status, answer.body["error"]) == (503, "not-configured")


async def test_a_bus_that_cannot_be_read_is_503_and_never_an_empty_answer() -> None:
    bus = await attached_bus()
    unreadable = type("Unreadable", (), {"event_bus": object()})()
    assert (await pull(await door(bus))).status == 204
    answer = await pull(await door(unreadable))
    assert (answer.status, answer.body) == (
        503,
        {"error": "bus-unavailable", "retryable": True},
    )


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ("", "runtime-id-invalid"),
        ("runtime_id=", "runtime-id-invalid"),
        ("runtime_id=" + "x" * 256, "runtime-id-invalid"),
        ("runtime_id=edge-1&max_records=0", "max-records-invalid"),
        ("runtime_id=edge-1&max_records=two", "max-records-invalid"),
        ("runtime_id=edge-1&wait=-1", "wait-invalid"),
        ("runtime_id=edge-1&wait=nan", "wait-invalid"),
        ("runtime_id=edge-1&wait=inf", "wait-invalid"),
        ("runtime_id=edge-1&runtime_id=edge-2", "query-field-not-allowed"),
        ("runtime_id=edge-1&tenant_id=" + T2, "query-field-not-allowed"),
        ("runtime_id=edge-1&claims=x", "query-field-not-allowed"),
    ],
)
async def test_a_malformed_query_is_refused_by_name(query: str, reason: str) -> None:
    answer = await pull(await door(await attached_bus()), query=query)
    assert (answer.status, answer.body) == (422, {"error": reason})


async def test_only_get_on_the_exact_path_is_served() -> None:
    app = await door(await attached_bus())
    assert (await pull(app, method="POST")).status == 405
    assert (await pull(app, path=PREFIX + "/other")).status == 404


async def test_one_tenants_waiting_pulls_do_not_use_up_anothers() -> None:
    bus = await attached_bus()
    app = await door(bus, max_inflight_pulls=3, max_inflight_pulls_per_tenant=1)
    waiting = asyncio.create_task(pull(app, wait=5))
    await asyncio.sleep(0.05)
    refused = await pull(app, "edge-2")
    assert (refused.status, refused.body["error"]) == (503, "inflight-exceeded")
    assert (await pull(app, "edge-b", tenant_id=T2)).status == 204
    await bus.send(T1, b"go", to="edge-1")
    assert (await waiting).values == [b"go"]
    assert (await pull(app, "edge-2")).status == 200


async def test_the_wait_is_capped_by_the_settings() -> None:
    app = await door(await attached_bus(), max_wait_s=0.05)
    answer = await asyncio.wait_for(pull(app, wait=3600), 2)
    assert answer.status == 204


def test_the_package_registers_the_reader_plugin_the_mount_needs() -> None:
    from importlib.metadata import entry_points

    [found] = [
        entry
        for entry in entry_points(group="onex.domain_plugins")
        if entry.name == "bus_record_reader"
    ]
    assert found.load() is PluginBusRecordReader
