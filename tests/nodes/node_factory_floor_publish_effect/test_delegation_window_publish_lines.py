# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish lines of the delegation window: envelope payload, chunking, and failure readings (OMN-23391)."""

import json
from types import SimpleNamespace

import pytest

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.floor_projection import ModelFloorProjectionPublishOverlay
from omnimarket.nodes.node_factory_floor_publish_effect.handlers import (
    handler_factory_floor_publish as window_module,
)
from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
    load_runtime,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    LocalSsh,
    _request,
)

pytestmark = pytest.mark.unit

OVERLAY = ModelFloorProjectionPublishOverlay(
    bus="kafka", bus_lane="lane-x", projection_id="any"
)
READ_WINDOW = {
    "generated_at": "2027-01-01T11:59:00+00:00",
    "outcomes": [],
    "status": "read",
}


def test_read_window_sent_with_whole_document_as_payload(monkeypatch):
    """A read window is sent with its whole document as the envelope payload."""
    monkeypatch.setattr(window_module, "load_store_setting", lambda *_a, **_k: OVERLAY)
    captured = []

    async def fake(_overlay, _env, _topic, envelope):
        captured.append(envelope)
        return True

    monkeypatch.setattr(window_module, "publish_with_overlay", fake)
    result = HandlerFactoryFloorPublish._publish_window(
        load_runtime(), dict(READ_WINDOW), {}
    )
    assert result == ""
    assert len(captured) >= 1
    assert captured[0].payload == dict(READ_WINDOW)


def test_large_window_sent_as_every_part(monkeypatch):
    """A window larger than one record is sent as EVERY part."""
    monkeypatch.setattr(window_module, "load_store_setting", lambda *_a, **_k: OVERLAY)
    monkeypatch.setattr(window_module, "max_record_bytes", lambda _headroom: 700)
    captured = []

    async def fake(_overlay, _env, _topic, envelope):
        captured.append(envelope)
        return True

    monkeypatch.setattr(window_module, "publish_with_overlay", fake)
    long_report = {
        "generated_at": "2027-01-01T11:59:00+00:00",
        "outcomes": [],
        "status": "read",
        "data": "x" * 3000,
    }
    result = HandlerFactoryFloorPublish._publish_window(load_runtime(), long_report, {})
    assert result == ""
    assert len(captured) > 1
    n = len(captured)
    for i, part in enumerate(captured):
        assert part.chunk_index == i
        assert part.chunk_total == n
    fragments = [next(iter(part.payload.values())) for part in captured]
    joined = "".join(fragments)
    assert json.loads(joined) == long_report


def test_overlay_error_returns_message_and_sends_nothing(monkeypatch):
    """When loading the overlay raises NodeOverlayError, _publish_window returns the message."""

    def raise_overlay(*_a, **_k):
        raise NodeOverlayError("no record")

    monkeypatch.setattr(window_module, "load_store_setting", raise_overlay)
    captured = []

    async def fake(_overlay, _env, _topic, envelope):
        captured.append(envelope)
        return True

    monkeypatch.setattr(window_module, "publish_with_overlay", fake)
    result = HandlerFactoryFloorPublish._publish_window(
        load_runtime(), dict(READ_WINDOW), {}
    )
    assert "no record" in result
    assert len(captured) == 0


def test_publish_raises_runtime_error(monkeypatch):
    """When publish_with_overlay raises RuntimeError, _publish_window returns the error string."""
    monkeypatch.setattr(window_module, "load_store_setting", lambda *_a, **_k: OVERLAY)

    async def fake(_overlay, _env, _topic, envelope):
        raise RuntimeError("boom")

    monkeypatch.setattr(window_module, "publish_with_overlay", fake)
    result = HandlerFactoryFloorPublish._publish_window(
        load_runtime(), dict(READ_WINDOW), {}
    )
    assert result == "publish failed (RuntimeError)"


def test_publish_returns_false(monkeypatch):
    """When publish_with_overlay returns False, _publish_window returns broker message."""
    monkeypatch.setattr(window_module, "load_store_setting", lambda *_a, **_k: OVERLAY)

    async def fake(_overlay, _env, _topic, envelope):
        return False

    monkeypatch.setattr(window_module, "publish_with_overlay", fake)
    result = HandlerFactoryFloorPublish._publish_window(
        load_runtime(), dict(READ_WINDOW), {}
    )
    assert result == "the overlay names no broker"


def test_handler_writes_stderr_when_window_not_sent(monkeypatch, capsys, tmp_path):
    """When the publish handler's window is not sent, it writes to stderr."""
    monkeypatch.setattr(window_module, "load_store_setting", lambda *_a, **_k: OVERLAY)

    async def fake(_overlay, _env, _topic, envelope):
        return False

    monkeypatch.setattr(window_module, "publish_with_overlay", fake)

    class FakeReport:
        def __init__(self, *_a, **_k):
            pass

        def handle(self, *_a, **_k):
            return SimpleNamespace(report=READ_WINDOW)

    monkeypatch.setattr(window_module, "HandlerDelegationReport", FakeReport)
    request = _request(tmp_path).model_copy(update={"refresh_delegation": True})
    HandlerFactoryFloorPublish(LocalSsh()).handle(request, environ={})
    captured = capsys.readouterr()
    assert (
        "delegation window not published: the overlay names no broker" in captured.err
    )
