# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28013: the lab forwarder sends several batches at once, sends a record larger than one batch alone and
unchanged, sends the records it parked as too large again, and takes every limit from its settings document."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    ModelIngestReply,
)
from omnimarket.models.overlay_documents.model_hook_cloud_forward_overlay import (
    ModelHookCloudForwardOverlay,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ClaimingSpool,
    ForwardSpool,
    OutboxClaims,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward import (
    HandlerHookCloudForward,
)
from tests.unit.nodes.node_hook_cloud_forward_effect.test_handler_hook_cloud_forward import (
    MAC,
    NOW,
    _event,
    _forward,
    _read,
    _sent_values,
    _Source,
    _tick,
    _Transport,
)

pytestmark = pytest.mark.unit


class _Gate(_Transport):
    """A door that holds every post until ``parties`` posts are in flight together."""

    def __init__(self, parties: int) -> None:
        super().__init__()
        self.barrier = threading.Barrier(parties)

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        self.barrier.wait(timeout=2)
        return super().post(url, token, body, timeout_s)


class _SizedDoor(_Transport):
    """A door that refuses a body over its byte limit, as the batch ingest door does."""

    def __init__(self, max_body_bytes: int) -> None:
        super().__init__()
        self.max_body_bytes = max_body_bytes

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        if len(body) > self.max_body_bytes:
            return ModelIngestReply(status=413, body={"error": "body-too-large"})
        return super().post(url, token, body, timeout_s)


def test_two_views_never_claim_the_same_record(tmp_path: Path) -> None:
    for i in range(5):
        (tmp_path / f"{i}.json").write_text("{}")
    claims = OutboxClaims()
    a, b = ClaimingSpool(tmp_path, claims), ClaimingSpool(tmp_path, claims)
    assert [p.name for p in a.pending(3)] == ["0.json", "1.json", "2.json"]
    assert [p.name for p in b.pending(3)] == ["3.json", "4.json"]
    a.release()
    assert [p.name for p in b.pending(10)] == ["0.json", "1.json", "2.json"]


def test_the_settings_number_of_posts_are_in_flight_together(tmp_path: Path) -> None:
    values = [_event(MAC, NOW - 1, content=f"c{i}") for i in range(8)]
    door = _Gate(4)
    outcome = _tick(
        tmp_path,
        "via-lab",
        _Source([_read(values)]),
        door,
        forward=_forward(concurrent_posts=4, batch_size=2),
    )
    assert (outcome.sent, outcome.outbox, outcome.parked) == (8, 0, 0)
    assert sorted(_sent_values(door)) == sorted(values)
    assert outcome.posts == 4
    assert set(outcome.phase_seconds) == {"broker_read", "intake", "release", "send"}


def test_a_record_larger_than_one_batch_is_sent_alone_unchanged(
    tmp_path: Path,
) -> None:
    large = _event(MAC, NOW - 1, content="x" * 20_000)
    small = _event(MAC, NOW - 1)
    door = _SizedDoor(64_000)
    outcome = _tick(
        tmp_path,
        "via-lab",
        _Source([_read([large, small])]),
        door,
        forward=_forward(max_batch_bytes=8_192, max_record_bytes=64_000),
    )
    assert (outcome.sent, outcome.outbox, outcome.parked) == (2, 0, 0)
    assert sorted(_sent_values(door)) == sorted([large, small])


def test_a_record_the_door_refuses_for_size_is_parked_not_retried(
    tmp_path: Path,
) -> None:
    large = _event(MAC, NOW - 1, content="x" * 20_000)
    outcome = _tick(
        tmp_path,
        "via-lab",
        _Source([_read([large])]),
        _SizedDoor(10_000),
        forward=_forward(max_batch_bytes=8_192, max_record_bytes=64_000),
    )
    assert (outcome.sent, outcome.outbox, outcome.parked) == (0, 0, 1)
    parked = ForwardSpool(tmp_path).outbox.parked_dir
    assert [p.read_bytes() for p in parked.glob("0*[0-9].json")] == [large]


def test_a_parked_record_is_sent_again_once_it_fits(tmp_path: Path) -> None:
    large = _event(MAC, NOW - 1, content="x" * 20_000)
    first = _tick(
        tmp_path,
        "via-lab",
        _Source([_read([large])]),
        _Transport(),
        forward=_forward(max_batch_bytes=8_192),
    )
    assert first.parked == 1
    door = _Transport()
    again = _tick(
        tmp_path,
        "via-lab",
        _Source([]),
        door,
        now=NOW + 60,
        forward=_forward(max_batch_bytes=64_000),
    )
    assert (again.requeued, again.sent, again.outbox) == (1, 1, 0)
    assert _sent_values(door) == [large]
    assert list(ForwardSpool(tmp_path).outbox.parked_dir.iterdir()) == []


def test_every_limit_is_named_by_the_settings_document() -> None:
    bare = ModelHookCloudForwardOverlay()
    assert {
        "batch_size",
        "max_batch_bytes",
        "max_intake_records",
        "request_timeout_seconds",
        "backoff_initial_seconds",
        "backoff_max_seconds",
        "grace_seconds",
    } <= set(bare.missing())
    assert bare.batch_size is None
    assert bare.max_batch_bytes is None


def test_intake_flushes_once_not_once_per_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(os, "fsync", lambda _fd: calls.append("fsync"))
    monkeypatch.setattr(os, "sync", lambda: calls.append("sync"))
    values = [_event(MAC, NOW, content=f"c{i}") for i in range(50)]
    spool = ForwardSpool(tmp_path)
    HandlerHookCloudForward(spool).intake(
        _read(values), "onex.evt.omniclaude.hook-event.v1", (MAC,)
    )
    assert [p.read_bytes() for p in spool.held()] == values
    assert calls.count("sync") == 1
    # The held records' one flush, the two directories and the offsets file.
    assert calls.count("fsync") <= 3
