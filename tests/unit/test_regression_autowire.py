# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The regression node's contract-bound handlers are built by the runtime with no argument (OMN-26619).

Infra auto-wiring builds each handler a contract names with no constructor argument; a handler that requires ports is
quarantined, which under ``ONEX_WIRING_STRICT_MODE=1`` (the dev lane's setting) crash-loops the runtime. The ports are made
from the node's overlay on the first request instead, and a caller that passes every port gets exactly those ports.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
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
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.inmemory_adapters import (
    InMemoryChangeSource,
    InMemoryClaims,
    InMemoryRunSource,
    InMemorySeenStore,
    RecordingPublisher,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
    handler_delegation_check_regression as scan_module,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_delegation_check_regression import (
    HandlerDelegationCheckRegression,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_dev_build_record import (
    HandlerDevBuildRecord,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRebuildCompletedObserved,
    ModelRegressionScanRequest,
    ModelRegressionSettings,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
)
from tests.unit.regression_support import Rig, settings

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_delegation_check_transition_effect"
)
OVERLAY_FILE_ENV = "ONEX_DELEGATION_CHECK_REGRESSION_OVERLAY"
NOW = datetime(2026, 11, 23, 14, 45, tzinfo=UTC)


def test_the_scan_handler_is_built_with_no_argument() -> None:
    assert HandlerDelegationCheckRegression() is not None


def test_the_dev_build_handler_is_built_with_no_argument() -> None:
    assert HandlerDevBuildRecord() is not None


def test_a_partial_set_of_ports_is_refused() -> None:
    with pytest.raises(ValueError, match="every port"):
        HandlerDelegationCheckRegression(
            settings=settings(), claims=InMemoryClaims({}), seen=InMemorySeenStore()
        )
    with pytest.raises(ValueError, match="both"):
        HandlerDevBuildRecord(runtime_lane="dev")


def test_a_scan_with_no_registry_root_does_not_run_and_logs_one_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv(OVERLAY_FILE_ENV, raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    handler = HandlerDelegationCheckRegression()
    with caplog.at_level(logging.ERROR):
        for second in range(120):
            request = ModelRegressionScanRequest(now=NOW + timedelta(seconds=second))
            assert handler.handle(request) is None
    refusals = [r for r in caplog.records if "registry_root" in r.getMessage()]
    assert len(refusals) == 1


def test_a_refused_scan_reads_the_settings_once_a_minute_and_sees_a_correction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A tick every second must not read the settings every second, and a declared setting is picked up."""
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    clock = [100.0]
    reads: list[float] = []
    declared = [settings(registry_root=None)]

    def load() -> ModelRegressionSettings:
        reads.append(clock[0])
        return declared[0]

    monkeypatch.setattr(scan_module, "load_settings", load)
    handler = HandlerDelegationCheckRegression(monotonic=lambda: clock[0])
    request = ModelRegressionScanRequest(now=NOW, write=False)
    for _ in range(59):
        assert handler.handle(request) is None
        clock[0] += 1.0
    assert reads == [100.0]
    declared[0] = settings(registry_root=str(tmp_path))
    ran: list[str] = []

    def open_ports(*_: object, **__: object) -> None:
        ran.append("scan")
        raise LedgerRouteError("no route")

    monkeypatch.setattr(scan_module, "open_ports", open_ports)
    clock[0] += 1.0
    assert handler.handle(request) is not None
    assert reads == [100.0, 160.0]
    assert ran == ["scan"]


@pytest.mark.asyncio
async def test_a_wired_tick_with_no_registry_root_dead_letters_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The runtime's own wiring: the contract's tick subscription, the real handler, the boundary's dead-letter call."""
    monkeypatch.delenv(OVERLAY_FILE_ENV, raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ONEX_BOUNDARY_DLQ_ENABLED", "true")
    manifest = discover_contracts_from_paths([NODE / "contract.yaml"])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="local", group="regression-tick")
    dead_letters: list[str] = []

    async def record_dead_letter(**kwargs: object) -> bool:
        dead_letters.append(str(kwargs.get("error")))
        return True

    monkeypatch.setattr(bus, "_publish_raw_to_dlq", record_dead_letter, raising=False)
    await bus.start()
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    engine.freeze()
    for sequence in range(3):
        at = NOW + timedelta(seconds=sequence)
        tick = ModelRuntimeTick(
            now=at,
            scheduled_at=at,
            tick_id=uuid4(),
            sequence_number=sequence,
            correlation_id=uuid4(),
            scheduler_id="regression-tick",
            tick_interval_ms=1000,
        )
        envelope = ModelEventEnvelope[ModelRuntimeTick](
            payload=tick, envelope_timestamp=at
        )
        await bus.publish(
            "onex.intent.platform.runtime-tick.v1",
            None,
            envelope.model_dump_json().encode("utf-8"),
            None,
        )
    await asyncio.sleep(1.0)
    await bus.close()
    assert dead_letters == []


def test_the_dev_build_handler_keeps_a_build_in_the_file_the_overlay_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    document = yaml.safe_load((NODE / "overlay.example.yaml").read_text("utf-8"))
    document["registry_root"] = str(tmp_path)
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    request = ModelRebuildCompletedObserved(
        git_sha="a" * 40, completed_at=NOW, runtime_lane="dev"
    )
    recorded = HandlerDevBuildRecord().handle(request)
    assert recorded.recorded is True
    kept = tmp_path / "state/delegation-check-regression/dev-builds.jsonl"
    assert kept.is_file()
    assert "a" * 40 in kept.read_text("utf-8")


def test_explicit_ports_are_used_as_given() -> None:
    rig = Rig({})
    handler = HandlerDelegationCheckRegression(
        settings=rig.settings,
        runs=InMemoryRunSource({}),
        changes=InMemoryChangeSource(),
        claims=InMemoryClaims({}),
        seen=InMemorySeenStore(),
        publisher=RecordingPublisher(),
    )
    result = handler.handle(ModelRegressionScanRequest(now=NOW, write=False))
    assert result.events == ()
