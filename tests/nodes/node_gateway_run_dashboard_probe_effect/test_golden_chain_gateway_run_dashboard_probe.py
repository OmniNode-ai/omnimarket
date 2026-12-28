# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One runtime tick through the kernel's own wiring, to the run event and the alarm request.

The golden chain has the real ``onex``, a replayed gateway, the real dashboard and Chrome, and skips by name on a host
without them. The error chain needs none of them, so it runs everywhere.

Failure modes: the contract does not wire; the runtime gives the handler no publisher, so no alarm can leave; Chrome cannot
start under the runtime; the key saved for this gateway is not found, or a key saved for another one is taken for it.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.handlers.handler_gateway_run_dashboard_probe_scheduled import (
    ALARM_REQUESTS,
    NODE_NAME,
)
from tests.nodes.node_gateway_run_dashboard_probe_effect.replay import (
    OTHER_TENANT_WORKFLOW,
    RECEIPT,
    chrome_binary,
    onex_bin_dir,
)
from tests.nodes.node_gateway_run_dashboard_probe_effect.replay_gateway import (
    ReplayGateway,
)
from tests.nodes.node_gateway_run_dashboard_probe_effect.test_probe_schedule import (
    T0,
    tick,
)

CONTRACT = (
    Path(__file__).parents[3] / "src/omnimarket/nodes" / NODE_NAME / "contract.yaml"
)
TICK_TOPIC = "onex.intent.platform.runtime-tick.v1"
RUN_TOPIC = "onex.evt.omnimarket.schedule-run.v1"


def _save_key(home: Path, gateway_url: str, key: str) -> Path:
    """Save the key as a person does, with the client's own command."""
    home.mkdir()
    subprocess.run(
        [
            f"{onex_bin_dir()}/onex", "cloud", "login", "--base-url", gateway_url,
            "--tenant-slug", "test-customer", "--api-key-stdin",
        ],
        input=key, text=True, check=True, capture_output=True, timeout=60,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
    )  # fmt: skip
    return home / ".onex"


async def _one_tick(within_s: float) -> dict[str, dict[str, object]]:
    """Wire the contract as the kernel does, publish one tick, return what came out by topic."""
    manifest = discover_contracts_from_paths([CONTRACT])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="probe", group="probe")
    await bus.start()
    seen: dict[str, dict[str, object]] = {}
    both = asyncio.Event()

    async def collect(message: object) -> None:
        body = json.loads(bytes(getattr(message, "value", b"")))
        seen[str(getattr(message, "topic", ""))] = body.get("payload", body)
        if len(seen) == 2:
            both.set()

    for topic in (ALARM_REQUESTS, RUN_TOPIC):
        await bus.subscribe(topic, on_message=collect, group_id=f"seen-{topic}")
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    assert report.total_wired == 1
    engine.freeze()
    due = tick(T0)
    envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload=due.model_dump(mode="json"),
        correlation_id=due.correlation_id,
        envelope_timestamp=T0,
    )
    await bus.publish(TICK_TOPIC, None, envelope.model_dump_json().encode(), None)
    await asyncio.wait_for(both.wait(), timeout=within_s)
    await bus.close()
    return seen


def _deploy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **probe: object) -> None:
    """Put the overlay where the runtime looks for it."""
    held = tmp_path / "overlays" / NODE_NAME
    held.mkdir(parents=True)
    (held / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "job_id": "gateway_run_dashboard_probe",
                "run_interval_seconds": 86400,
                "grace_seconds": 3600,
                "state_dir": str(tmp_path / "state"),
                "history_keep": 5,
                "probe": {
                    "other_tenant_workflow_id": OTHER_TENANT_WORKFLOW,
                    "onex_timeout_seconds": 300,
                    "page_timeout_seconds": 20,
                    "page_poll_seconds": 0.1,
                }
                | probe,
            }
        )
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "overlays"))


@pytest.mark.unit
async def test_a_tick_on_a_host_that_cannot_check_ends_in_an_alarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _deploy(
        tmp_path,
        monkeypatch,
        base_url="https://gateway.example.com",
        customer_onex_home=str(tmp_path / "customer"),
        onex_bin_dir=str(tmp_path / "no-onex"),
        chrome_binary=str(tmp_path / "no-chrome"),
    )
    seen = await _one_tick(within_s=15)
    assert seen[RUN_TOPIC]["outcome"] == "failed"
    assert seen[ALARM_REQUESTS]["outcome"] == "ALARM"
    alarms = seen[ALARM_REQUESTS]["alarms"]
    assert isinstance(alarms, list)
    assert {alarm["subject"] for alarm in alarms} == {
        "the customer key is in place",
        "onex is installed",
        "Chrome is installed",
    }
    kept = json.loads((tmp_path / "state" / "runs.jsonl").read_text())
    assert kept["verdict"] == "PRECONDITION-ABSENT"
    assert kept["alarm_requested"] is True


@pytest.mark.integration
@pytest.mark.skipif(
    onex_bin_dir() is None or chrome_binary() is None,
    reason="needs an installed onex (WF_ONEX or PATH) and Chrome",
)
@pytest.mark.parametrize("key_is_for_this_gateway", [True, False])
async def test_a_tick_probes_in_chrome_and_reports_on_the_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key_is_for_this_gateway: bool
) -> None:
    key = f"onxk_replay_{uuid4().hex}"
    with ReplayGateway(
        api_key=key, receipt=RECEIPT, tenant_b_workflow_id=OTHER_TENANT_WORKFLOW
    ) as gateway:
        saved_for = (
            gateway.base_url if key_is_for_this_gateway else "https://other.example.com"
        )
        _deploy(
            tmp_path,
            monkeypatch,
            base_url=gateway.base_url,
            customer_onex_home=str(_save_key(tmp_path / "customer", saved_for, key)),
            onex_bin_dir=onex_bin_dir(),
            chrome_binary=chrome_binary(),
        )
        seen = await _one_tick(within_s=90)
    paid = gateway.requests.count(("POST", "/v1/workflows"))
    screenshot = tmp_path / "state" / "runs-page.png"
    if key_is_for_this_gateway:
        assert seen[RUN_TOPIC]["outcome"] == "completed", seen
        assert seen[ALARM_REQUESTS]["outcome"] == "OK"
        assert paid == 1
        assert screenshot.stat().st_size > 10_000
    else:
        assert seen[RUN_TOPIC]["outcome"] == "failed"
        assert "the customer key is in place" in str(seen[RUN_TOPIC]["detail"])
        assert seen[ALARM_REQUESTS]["outcome"] == "ALARM"
        assert paid == 0
        assert not screenshot.exists()
    assert key not in json.dumps(seen) + (tmp_path / "state/runs.jsonl").read_text()
