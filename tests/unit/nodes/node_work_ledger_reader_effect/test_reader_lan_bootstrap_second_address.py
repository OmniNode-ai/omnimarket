# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the PR guard's reader and the pinned query client with no live broker."""

from __future__ import annotations

import asyncio
import gc
import json
import socket
import threading
import time
import weakref
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_infra.cli import delegate_lane_credentials
from omnibase_infra.handlers import handler_work_ledger_query as infra

from omnimarket.models.model_work_ledger_reader import ModelBusSessionReadRoute
from omnimarket.nodes.node_pr_duplicate_snapshot_effect.handlers.ledger_claims_read import (
    load_ledger_read_config,
)
from omnimarket.nodes.node_work_ledger_reader_effect import (
    runtime_work_ledger_reader as cli,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    build_point_read,
    open_claims_query,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.session_resolution import (
    lookup,
)
from omnimarket.nodes.node_work_ledger_reader_effect.overlay import load_overlay
from tests.helpers.fake_ledger_rows import render_open_claims

pytestmark = pytest.mark.unit

PRIMARY = "primary.invalid"
SECONDARY = "secondary.invalid"
CLAIMS = render_open_claims(["2026-01-01T00:00:00Z | CLAIM | lane=peer | ticket=OMN-1"])


@pytest.mark.parametrize("injected", [None, {}, {"OMNI_HOME": "fixture"}])
def test_lan_bootstrap_second_address_leaves_lane_defaults_to_infra(
    injected: dict[str, str] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only Infra chooses a default when the caller omits its mapping."""
    forwarded: list[bool] = []

    def capture(lane: str, *, environ: object) -> None:
        forwarded.append(lane == "dev" and environ is injected)
        raise ValueError("isolated lane refusal")

    monkeypatch.setattr(delegate_lane_credentials, "resolve_lane_binding", capture)
    route = ModelBusSessionReadRoute(
        kind="bus-session", bus_lane="dev", timeout_seconds=1
    )
    reader = build_point_read(route, injected)
    assert not forwarded
    assert (
        reader.read(open_claims_query()).error
        == "bus-session-failed:ValueError:isolated lane refusal"
    )
    assert forwarded == [True]


@pytest.mark.parametrize(
    ("unavailable", "selected", "fault"),
    [
        (set(), PRIMARY, ""),
        (set(), PRIMARY, "resolve-once"),
        (set(), PRIMARY, "broker-list"),
        ({PRIMARY}, SECONDARY, ""),
        ({PRIMARY, SECONDARY}, None, ""),
        ({PRIMARY}, None, "no-alternate"),
        ({PRIMARY}, SECONDARY, "explicit"),
        (set(), SECONDARY, "slow-default"),
        (set(), SECONDARY, "slow-short"),
        (set(), PRIMARY, "lost-answer"),
        ({PRIMARY}, SECONDARY, "cancel"),
    ],
)
def test_lan_bootstrap_second_address_for_duplicate_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    unavailable: set[str],
    selected: str | None,
    fault: str,
) -> None:
    guard = load_ledger_read_config()
    assert guard.reader == "pr-duplicate-guard-claims"
    lab = tmp_path / "config" / "lab"
    lab.mkdir(parents=True)
    bootstrap = f"{PRIMARY}:19092"
    if fault == "broker-list":
        bootstrap += ",peer.invalid:19092"
    lane = (
        f"lanes:\n  dev:\n    broker: {bootstrap}\n    security_protocol: PLAINTEXT\n"
    )
    if fault == "explicit":
        lane += "    broker_fallbacks:\n      - source: hook_edge_lane\n        advertised_names_from_bootstrap: true\n"
    if fault == "slow-short":
        lane += "    connect_deadline_seconds: 0.05\n"
    (lab / "ci_bus_lanes.yaml").write_text(lane)
    if fault != "no-alternate":
        (lab / "hook_edge_lane.yaml").write_text(
            f"known_lanes:\n  dev:\n    bootstrap_servers: {SECONDARY}:19092\n"
        )
    overlay = tmp_path / "overlay.yaml"
    example = Path(cli.__file__).with_name("overlay.example.yaml").read_text()
    overlay.write_text(
        example.replace("[inbox]", f"[{guard.reader}]").replace(
            "kind: inmemory",
            "kind: bus-session\n  bus_lane: dev\n  timeout_seconds: 1",
        )
    )
    env = {"ONEX_LEDGER_READER_OVERLAY": str(overlay), "OMNI_HOME": str(tmp_path)}
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "load_declared_overlay", load_overlay)
    started: list[str] = []
    closed: list[str] = []
    sent: list[dict[str, Any]] = []
    names: list[str] = []
    loops: list[asyncio.AbstractEventLoop] = []
    client = infra.load_work_ledger_query_client_config()
    release = threading.Event()
    slow = fault.startswith("slow-")

    def resolve(name: str, port: object, *args: Any, **kwargs: Any) -> list[Any]:
        assert str(port) == "19092"
        assert "," not in name
        names.append(name)
        if fault == "resolve-once" and not sent and names.count(name) > 1:
            raise socket.gaierror(socket.EAI_AGAIN, "bootstrap resolved twice")
        if name == PRIMARY and slow:
            release.wait(1.85)
            raise socket.gaierror(socket.EAI_NONAME, "slow lookup")
        if name in unavailable:
            raise socket.gaierror(socket.EAI_NONAME, "unknown host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 19092))]

    class Transport:
        def __init__(self, *, config: Any, **kwargs: Any) -> None:
            self.address: str = config.bootstrap_servers
            assert kwargs["topics"] == (client.completed_topic,)
            self.ready = False

        async def start(self) -> None:
            started.append(self.address)
            loops.append(asyncio.get_running_loop())
            first = self.address.partition(",")[0]
            host, port = first.split(":")
            await asyncio.get_running_loop().getaddrinfo(
                host, int(port), type=socket.SOCK_STREAM
            )
            if fault == "resolve-once":
                assert names == [PRIMARY]
            self.ready = True

        async def send(self, topic: str, *, value: bytes, **kwargs: Any) -> None:
            assert self.ready
            assert topic == client.point_command_topic
            sent.append(json.loads(value)["payload"])

        async def poll(self, **kwargs: Any) -> list[SimpleNamespace]:
            # The broker's reply metadata still advertises its original hostname.
            await asyncio.get_running_loop().getaddrinfo(
                PRIMARY, 19092, type=socket.SOCK_STREAM
            )
            if fault == "resolve-once":
                assert names == [PRIMARY, PRIMARY]
            if fault == "cancel":
                raise asyncio.CancelledError
            if fault == "lost-answer":
                raise socket.gaierror(socket.EAI_NONAME, "failure after publish")
            cid = sent[-1]["correlation_id"]
            reply = {
                "correlation_id": cid,
                "query": "open-claims",
                "status": "ok",
                "watermark": datetime.now(UTC).isoformat(),
                "page_size": 1,
                "lines": CLAIMS,
                "matched": 1,
            }
            return [
                SimpleNamespace(
                    value=json.dumps({"correlation_id": cid, "payload": reply}).encode()
                )
            ]

        async def close(self) -> None:
            closed.append(self.address)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(infra, "KafkaTransport", Transport)
    argv = [
        "--reader",
        guard.reader,
        "--query",
        "open-claims",
        "--window-hours",
        str(guard.window_hours),
    ]
    if fault == "cancel":
        with pytest.raises(asyncio.CancelledError):
            cli.main(argv, environ=env)
        assert len(sent) == 1
        assert closed == started
        assert loops[0].is_closed()
        assert "getaddrinfo" not in vars(loops[0])
        return
    before = time.monotonic()
    try:
        code = cli.main(argv, environ=env)
    finally:
        release.set()
    elapsed = time.monotonic() - before
    output = capsys.readouterr()
    if slow:
        assert elapsed < 1.5, (started, elapsed)
    assert closed == started
    assert all(loop.is_closed() and "getaddrinfo" not in vars(loop) for loop in loops)
    if selected is None or fault == "lost-answer":
        assert code == 69
        assert not output.out
    else:
        assert code == 0, output.err
        assert tuple(output.out.splitlines()) == CLAIMS
        assert "OPEN-CLAIM lane=peer" in output.out
    if selected is None:
        assert (SECONDARY in names) == (fault != "no-alternate")
        assert not sent
    else:
        assert started == [bootstrap if selected == PRIMARY else f"{selected}:19092"]
        assert len(sent) == 1
        assert sent[0]["sender"] == f"reader:{guard.reader}"
        assert names[-1] == selected
        if selected == PRIMARY:
            assert SECONDARY not in names


def test_lan_bootstrap_second_address_does_not_stack_stalled_resolvers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    workers: list[threading.Thread] = []
    loops: list[weakref.ReferenceType[asyncio.AbstractEventLoop]] = []

    def resolve(*args: Any) -> list[Any]:
        workers.append(threading.current_thread())
        release.wait(2)
        return []

    async def leave() -> None:
        loops.append(weakref.ref(asyncio.get_running_loop()))
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await lookup("blocked.invalid", 19092)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    try:
        for _ in range(3):
            asyncio.run(leave())
        assert len(workers) == 1
        assert workers[0].daemon
        gc.collect()
        assert all(ref() is None for ref in loops)
    finally:
        release.set()
        for worker in workers:
            worker.join(1)
    assert not workers[0].is_alive()
    # The next session must read a fresh answer.
    asyncio.run(lookup("blocked.invalid", 19092))
    assert len(workers) == 2
