# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command door: addressing, tenant scope, long-poll, lease and the contract's mount."""

from __future__ import annotations

import asyncio
from pathlib import Path

import yaml

from tests.nodes.node_gateway_command_door_effect.fakes import (
    T1,
    T2,
    call,
    make_app,
    mint,
    step,
)

CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_gateway_command_door_effect/contract.yaml"
)


def _err(body: dict[str, object] | None) -> object:
    return (body or {}).get("error")


async def test_pull_delivers_only_the_command_addressed_to_this_runtime() -> None:
    app = make_app()
    sent = await call(app, "POST", "/send", token=mint(), body=step("rt-1"))
    assert sent.status == 202
    assert sent.body is not None
    other = await call(
        app, "GET", "/pull", token=mint(), query="runtime_id=rt-2&wait=0"
    )
    assert other.status == 204
    got = await call(app, "GET", "/pull", token=mint(), query="runtime_id=rt-1&wait=0")
    assert got.status == 200
    assert got.body is not None
    assert got.body["command_id"] == sent.body["command_id"]
    assert got.body["tenant_id"] == T1
    assert "base_url" not in str(got.body)


async def test_pull_long_polls_until_a_command_arrives() -> None:
    app = make_app(max_wait_s=5)
    puller = asyncio.create_task(
        call(app, "GET", "/pull", token=mint(), query="runtime_id=rt-1&wait=4")
    )
    await asyncio.sleep(0.2)
    assert not puller.done()
    await call(app, "POST", "/send", token=mint(), body=step("rt-1"))
    got = await asyncio.wait_for(puller, 2)
    assert got.status == 200


async def test_pull_times_out_with_204() -> None:
    app = make_app()
    got = await call(
        app, "GET", "/pull", token=mint(), query="runtime_id=rt-1&wait=0.2"
    )
    assert got.status == 204
    assert got.body is None


async def test_cross_tenant_send_is_refused() -> None:
    app = make_app()
    body = {**step("rt-1"), "tenant_id": T2}
    refused = await call(app, "POST", "/send", token=mint(T1, "a"), body=body)
    assert (refused.status, _err(refused.body)) == (403, "tenant-mismatch")
    nested = step("rt-1", tenant_id=T2)
    refused = await call(app, "POST", "/send", token=mint(T1, "a"), body=nested)
    assert (refused.status, _err(refused.body)) == (403, "tenant-mismatch")
    nothing = await call(
        app, "GET", "/pull", token=mint(T1, "a"), query="runtime_id=rt-1&wait=0"
    )
    assert nothing.status == 204


async def test_another_tenants_runtime_never_receives_the_command() -> None:
    app = make_app()
    await call(app, "POST", "/send", token=mint(T1, "a"), body=step("rt-1"))
    stolen = await call(
        app, "GET", "/pull", token=mint(T2, "b"), query="runtime_id=rt-1&wait=0"
    )
    assert stolen.status == 204


async def test_another_tenant_cannot_complete_or_read_a_command() -> None:
    app = make_app()
    sent = await call(app, "POST", "/send", token=mint(T1, "a"), body=step("rt-1"))
    assert sent.body is not None
    cid = sent.body["command_id"]
    forged = {"command_id": cid, "runtime_id": "rt-1", "status": "ok", "answer": "x"}
    res = await call(app, "POST", "/result", token=mint(T2, "b"), body=forged)
    assert (res.status, _err(res.body)) == (404, "unknown-command")
    read = await call(
        app, "GET", "/result", token=mint(T2, "b"), query=f"command_id={cid}"
    )
    assert read.status == 404


async def test_result_round_trip_and_wrong_runtime_refused() -> None:
    app = make_app()
    sent = await call(app, "POST", "/send", token=mint(), body=step("rt-1"))
    assert sent.body is not None
    cid = sent.body["command_id"]
    await call(app, "GET", "/pull", token=mint(), query="runtime_id=rt-1&wait=0")
    bad = {"command_id": cid, "runtime_id": "rt-2", "status": "ok", "answer": "x"}
    assert (await call(app, "POST", "/result", token=mint(), body=bad)).status == 403
    ok = {
        "command_id": cid,
        "runtime_id": "rt-1",
        "status": "ok",
        "answer": "hello",
        "receipt": {"answering_model": "m"},
    }
    assert (await call(app, "POST", "/result", token=mint(), body=ok)).status == 202
    read = await call(app, "GET", "/result", token=mint(), query=f"command_id={cid}")
    assert read.body is not None
    assert read.body["state"] == "done"
    assert read.body["answer"] == "hello"


async def test_one_in_flight_per_runtime_then_redelivery_after_lease() -> None:
    app = make_app(lease_s=0.3, max_wait_s=1)
    await call(app, "POST", "/send", token=mint(), body=step("rt-1"))
    await call(app, "POST", "/send", token=mint(), body=step("rt-1"))
    first = await call(
        app, "GET", "/pull", token=mint(), query="runtime_id=rt-1&wait=0"
    )
    second = await call(
        app, "GET", "/pull", token=mint(), query="runtime_id=rt-1&wait=0"
    )
    assert first.status == 200
    assert second.status == 204
    await asyncio.sleep(0.4)
    again = await call(
        app, "GET", "/pull", token=mint(), query="runtime_id=rt-1&wait=0"
    )
    assert again.status == 200
    assert again.body is not None
    assert again.body["delivery_count"] == 2
    assert first.body is not None
    assert again.body["command_id"] == first.body["command_id"]


async def test_token_required_and_unknown_tenant_refused() -> None:
    app = make_app()
    assert (await call(app, "GET", "/pull", query="runtime_id=rt-1")).status == 401
    stranger = mint("33333333-3333-4333-8333-333333333333", "c")
    res = await call(app, "POST", "/send", token=stranger, body=step())
    assert (res.status, _err(res.body)) == (403, "tenant-unknown")


async def test_queue_cap_and_kind_allowlist() -> None:
    app = make_app(max_pending_per_runtime=1)
    assert (await call(app, "POST", "/send", token=mint(), body=step())).status == 202
    assert (await call(app, "POST", "/send", token=mint(), body=step())).status == 429
    other_kind = {**step("rt-9"), "kind": "shell"}
    assert (
        await call(app, "POST", "/send", token=mint(), body=other_kind)
    ).status == 422


def test_contract_declares_the_mount_and_is_experimental() -> None:
    doc = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert doc["http_mount"]["path_prefix"] == "/v1/gateway/commands"
    assert doc["lifecycle"] == "experimental"
    assert doc["event_bus"]["publish_topics"] == []
