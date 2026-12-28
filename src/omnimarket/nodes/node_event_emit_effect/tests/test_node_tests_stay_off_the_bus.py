# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-17427: a test that lives beside a node publishes nothing on the live bus.

These tests do not load tests/conftest.py, so one that drove the real delegation
port wrote its stand-in runs into the live record. The root conftest.py keeps them
in. The emit handler is replaced here by one that only counts, so a missing guard
turns this file red and still sends nothing.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.nodes import node_event_emit_effect
from omnimarket.nodes.node_build_loop_orchestrator import consumer
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
    event_folder,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers import adapter_publisher
from omnimarket.projection.runner import projection_runtime_binding_from_overlay_env

_BROKER_NAMES = ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_BROKER", "KAFKA_BROKERS")


class _StandIn(BaseModel):
    """An event with nothing in it."""


@pytest.fixture(scope="module", autouse=True)
def machine_spool(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Set what a machine with a bus sets, before the fixtures of each test run."""
    live = tmp_path_factory.mktemp("live-spool")
    with pytest.MonkeyPatch.context() as patch:
        for name in _BROKER_NAMES:
            patch.setenv(name, "broker.invalid:9092")
        patch.setenv("ONEX_EMIT_EFFECT_SPOOL_DIR", str(live))
        patch.setenv(
            "OMNIMARKET_PROJECTION_RUNTIME_BINDING_OVERLAY", str(live / "binding.yaml")
        )
        patch.delenv("ONEX_EMIT_EFFECT_SPOOL_ONLY", raising=False)
        yield live


@pytest.mark.unit
def test_an_event_published_beside_a_node_never_reaches_the_emit_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[str] = []

    class _CountingHandler:
        def __init__(self) -> None:
            built.append("built")

        def handle(self, request: object) -> None:
            built.append("handled")

    monkeypatch.setattr(
        node_event_emit_effect, "HandlerEventEmitEffect", _CountingHandler
    )

    accepted = EmitEffectTopicPublisher().publish(
        topic="onex.evt.omnimarket.stand-in.v1",
        event_type="stand-in",
        payload={},
        event_id="stand-in-1",
    )

    assert built == []
    # The caller is told the event was taken, as with a working bus.
    assert accepted is True


@pytest.mark.unit
def test_no_reader_of_a_broker_name_finds_one_beside_a_node(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One product reader for each of the three names; none of them opens a connection here."""
    asked: list[str] = []

    async def record(broker: str, group_id: str) -> None:
        asked.append(broker)

    monkeypatch.setattr(consumer, "_run_consumer", record)
    consumer.main()
    assert asked == [""]

    assert HandlerEventEmitEffect.message_server() == ""

    first, *_ = adapter_publisher.publish_topics()
    adapter_publisher.ContractEventPublisher().publish(first, _StandIn())
    # With no broker the event is written out; with one it is held back to be sent.
    assert first in capsys.readouterr().err


@pytest.mark.unit
def test_an_event_beside_a_node_is_kept_in_the_tests_own_folder(
    machine_spool: Path, tmp_path: Path
) -> None:
    folder, _ = event_folder()
    assert folder != machine_spool
    assert tmp_path in folder.parents


@pytest.mark.unit
def test_no_record_store_is_configured_beside_a_node() -> None:
    """The overlay variables are cleared here, so no record store is resolved."""
    assert projection_runtime_binding_from_overlay_env() is None
