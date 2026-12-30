# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The expiry alarm's settings live in the store, a null expiry is a reading, and delivery rides the alarm delivery node (OMN-26026)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelAlarmDelivery,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_tailscale_key_expiry_alarm_effect.adapters.tailnet_status import (
    read_status,
)
from omnimarket.nodes.node_tailscale_key_expiry_alarm_effect.handlers.handler_key_expiry_alarm import (
    HandlerKeyExpiryTick,
)
from omnimarket.nodes.node_tailscale_key_expiry_alarm_effect.models import (
    ModelKeyExpiryTickRequest,
)
from omnimarket.nodes.node_tailscale_key_expiry_alarm_effect.overlay import (
    NODE_NAME,
    ModelKeyExpiryOverlay,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 19, 13, tzinfo=UTC)
NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
KEYS = {"owner", "channel_library", "host_aliases", "watching_host"}


def _document(*peers: tuple[str, str, str | None]) -> dict[str, Any]:
    return {
        "BackendState": "Running",
        "Self": {"HostName": "watcher", "DNSName": "watcher.tailnet.test."},
        "Peer": {
            f"key-{index}": {
                "HostName": host,
                "DNSName": f"{dns}.tailnet.test.",
                **({"KeyExpiry": expiry} if expiry else {}),
            }
            for index, (host, dns, expiry) in enumerate(peers)
        },
    }


def test_alarm_settings_are_declared_settable_in_the_store() -> None:
    contract = yaml.safe_load(
        (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    declared = {
        spec.key
        for spec in load_settable_settings(contract)
        if spec.overlay_id == NODE_NAME
    }
    assert declared == KEYS


def test_store_document_holding_one_key_is_a_valid_first_document() -> None:
    loaded = load_structured_overlay(
        NODE_NAME,
        ModelKeyExpiryOverlay,
        explicit={"schema_version": 1, "owner": "pool-owner"},
    )
    assert loaded.owner == "pool-owner"
    assert loaded.host_aliases == {}


def test_peer_with_no_expiry_is_a_reading_and_a_host_with_no_peer_is_unread(
    tmp_path: Path,
) -> None:
    aliases = {"lab-a": ("tail-a",), "lab-b": ("tail-b",), "lab-c": ("tail-c",)}
    document = _document(
        ("tail-a", "tail-a", None),
        ("tail-b", "tail-b", (NOW + timedelta(days=90)).isoformat()),
    )
    handler = HandlerKeyExpiryTick(
        overlay=ModelKeyExpiryOverlay(owner="pool-owner"),
        aliases=aliases,
        state_dir=tmp_path,
        read_status_document=lambda: document,
        deliver=lambda _request: pytest.fail("nothing is due"),
    )
    result = handler.handle(ModelKeyExpiryTickRequest(now=NOW, probe=True))
    assert result.unread_hosts == ("lab-c",)
    assert result.readings["lab-a"] == "no-expiry"
    assert result.readings["lab-b"] == (NOW + timedelta(days=90)).isoformat()
    assert "lab-c" not in result.readings


def test_peer_names_match_a_lab_host_entry_by_normalised_label() -> None:
    readings = read_status(
        _document(("Studio Host", "studio-host", None)),
        {"lab-a": ("Studio_Host",)},
        NOW,
    )
    assert readings is not None
    assert set(readings) == {"lab-a", "watching-host"}


def test_alarm_is_delivered_through_the_alarm_delivery_node(tmp_path: Path) -> None:
    seen: list[ModelLabAlarmDeliveryRequest] = []

    def deliver(request: ModelLabAlarmDeliveryRequest) -> ModelLabAlarmDeliveryResult:
        seen.append(request)
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.DELIVERED,
            deliveries=tuple(
                ModelAlarmDelivery(
                    key=alarm.key,
                    channel=EnumDeliveryStep.DELIVERED,
                    channel_ref="1795093200.000001",
                    ledger=EnumDeliveryStep.FAILED,
                    failure="ledger bus refused",
                )
                for alarm in request.alarms
            ),
            cleared=(),
            retried=(),
            state_kept=True,
        )

    expiry = (NOW + timedelta(days=13)).isoformat()
    handler = HandlerKeyExpiryTick(
        overlay=ModelKeyExpiryOverlay(owner="pool-owner"),
        aliases={"lab-a": ("tail-a",)},
        state_dir=tmp_path,
        read_status_document=lambda: _document(("tail-a", "tail-a", expiry)),
        deliver=deliver,
    )
    result = handler.handle(ModelKeyExpiryTickRequest(now=NOW))
    assert (result.due, result.raised, result.delivered) == (1, 1, 1)
    assert result.push_refused == ()
    (request,) = seen
    assert request.condition == "tailscale-key-expiry"
    assert [alarm.subject for alarm in request.alarms] == ["lab-a"]
    assert "owner=pool-owner" in request.alarms[0].detail
    (row,) = (tmp_path / "alarms").glob("*.json")
    assert json.loads(row.read_text())["message_ref"] == "1795093200.000001"


def test_store_document_may_hold_the_watching_host() -> None:
    from omnimarket.models.overlay_documents.model_key_expiry_alarm_overlay import (
        ModelKeyExpiryAlarmOverlay,
    )

    assert (
        ModelKeyExpiryAlarmOverlay.model_validate(
            {"schema_version": 1, "watching_host": "lab-watcher"}
        ).watching_host
        == "lab-watcher"
    )
