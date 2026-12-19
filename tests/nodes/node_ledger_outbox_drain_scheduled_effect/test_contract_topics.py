# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled drain subscribes to the runtime tick and uses the shared overlay model."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

import pytest
import yaml

from omnimarket.models.overlay_documents.model_ledger_outbox_drain_schedule_overlay import (
    ModelLedgerOutboxDrainScheduleOverlay,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_ledger_outbox_drain_scheduled_effect/contract.yaml"
)


def test_subscription_and_terminal_event() -> None:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    subs = loaded["input_subscriptions"]
    assert [(s["topic"], s["operation"]) for s in subs] == [
        ("onex.intent.platform.runtime-tick.v1", "ledger_outbox_drain.scheduled_tick")
    ]
    assert loaded["terminal_event"] in loaded["event_bus"]["publish_topics"]
    assert loaded["terminal_event"] == "onex.evt.omnimarket.schedule-run.v1"
    assert [e["topic"] for e in loaded["published_events"]] == [
        "onex.evt.omnimarket.schedule-run.v1"
    ]


def test_schedule_overlay_uses_the_shared_document_model() -> None:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    module, _, name = loaded["runtime"]["schedule_overlay"]["model"].rpartition(".")
    assert getattr(import_module(module), name) is ModelLedgerOutboxDrainScheduleOverlay
