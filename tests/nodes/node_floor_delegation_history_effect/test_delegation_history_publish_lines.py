# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish lines of the delegation history effect: envelope payload, chunking, and failure readings."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from omnimarket.models.floor_projection import (
    ModelFloorProjectionDeclaration,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.nodes.node_floor_delegation_history_effect.handlers import (
    handler_floor_delegation_history as history_module,
)

from .support import FakeRunner
from .test_golden_chain_floor_delegation_history_effect import _handler, _hosts, _run

pytestmark = pytest.mark.unit

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
OVERLAY = ModelFloorProjectionPublishOverlay(
    bus="kafka", bus_lane="lane-x", projection_id="any"
)


def bare_handler():
    handler = object.__new__(history_module.HandlerFloorDelegationHistory)
    contract = yaml.safe_load(history_module.OWN_CONTRACT.read_text("utf-8"))
    handler._rt = SimpleNamespace(
        history_projection=ModelFloorProjectionDeclaration.model_validate(
            contract["runtime"]["history_projection"]
        )
    )
    handler._environ = {}
    return handler


def _capture(monkeypatch, result=True):
    sent = []

    async def fake(_overlay, _env, _topic, envelope):
        sent.append(envelope)
        return result

    monkeypatch.setattr(history_module, "load_store_setting", lambda *_a, **_k: OVERLAY)
    monkeypatch.setattr(history_module, "publish_with_overlay", fake)
    return sent


def test_publish_sends_whole_document_as_envelope_payload(monkeypatch):
    sent = _capture(monkeypatch)
    doc = {"series": [1, 2], "note": "whole"}
    reason = bare_handler()._publish(json.dumps(doc), NOW)
    assert reason == ""
    assert len(sent) == 1
    assert sent[0].payload == doc
    assert sent[0].as_of == NOW


def test_publish_large_document_sends_every_chunk_in_order(monkeypatch):
    sent = _capture(monkeypatch)
    monkeypatch.setattr(history_module, "max_record_bytes", lambda _headroom: 700)
    doc = {"blob": "x" * 3000, "id": "large"}
    reason = bare_handler()._publish(json.dumps(doc), NOW)
    assert reason == ""
    assert len(sent) > 1
    n = len(sent)
    assert [part.chunk_index for part in sent] == list(range(n))
    assert all(part.chunk_total == n for part in sent)
    joined = "".join(next(iter(part.payload.values())) for part in sent)
    assert json.loads(joined) == doc


def test_publish_load_store_setting_failure_returns_reason_and_sends_nothing(
    monkeypatch,
):
    sent = []

    async def fake(_overlay, _env, _topic, envelope):
        sent.append(envelope)
        return True

    def boom(*_a, **_k):
        raise RuntimeError("no record")

    monkeypatch.setattr(history_module, "load_store_setting", boom)
    monkeypatch.setattr(history_module, "publish_with_overlay", fake)
    reason = bare_handler()._publish(json.dumps({"a": 1}), NOW)
    assert "no record" in reason
    assert sent == []


def test_publish_broker_exception_returns_publish_failed(monkeypatch):
    async def boom(_overlay, _env, _topic, envelope):
        raise RuntimeError("broker down")

    monkeypatch.setattr(history_module, "load_store_setting", lambda *_a, **_k: OVERLAY)
    monkeypatch.setattr(history_module, "publish_with_overlay", boom)
    assert (
        bare_handler()._publish(json.dumps({"a": 1}), NOW)
        == "publish failed (RuntimeError)"
    )


def test_publish_false_return_returns_no_broker(monkeypatch):
    _capture(monkeypatch, result=False)
    assert (
        bare_handler()._publish(json.dumps({"a": 1}), NOW)
        == "the overlay names no broker"
    )


def test_handle_publish_failure_is_reported_but_result_stays_ok(
    monkeypatch, tmp_path: Path
):
    _capture(monkeypatch, result=False)
    result = _run(_handler(FakeRunner(reports=_hosts())), tmp_path)
    assert result.ok is True
    assert "; not published: the overlay names no broker" in result.detail
