# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request tests of the stability lane refresh: one command published, answers awaited.

The publisher and waiter are fakes, so no broker is needed. The golden pass publishes exactly one
ModelStabilityRefreshCommand with execute=False on the request topic, keyed by the correlation id,
and asks the waiter for exactly the four answer topics; a refused answer exits 0; no answer exits 2;
two main runs use different correlation ids.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence

import pytest

from omnimarket.nodes.node_stability_lane_refresh_effect import (
    runtime_stability_refresh_request as request,
)
from omnimarket.nodes.node_stability_lane_refresh_effect.handlers.handler_stability_lane_refresh import (
    load_topics,
)
from omnimarket.nodes.node_stability_lane_refresh_effect.overlay import (
    ModelStabilityHostOverlay,
    ModelStabilityServeOverlay,
)
from tests.nodes.node_stability_lane_refresh_effect.stability_support import overlay

pytestmark = pytest.mark.unit

TOPICS = load_topics()
ANSWER_TOPICS = [
    TOPICS["stability_refresh_pin_accepted"],
    TOPICS["stability_refresh_refused"],
    TOPICS["stability_refresh_completed"],
    TOPICS["stability_refresh_failed"],
]


def _serve_overlay() -> ModelStabilityHostOverlay:
    return overlay(
        serve=ModelStabilityServeOverlay(
            bus_lane="example-bus-lane",
            workspace_root="/example/omninode",
            consumer_group="example-box-stability-refresh",
            max_records=100,
            read_timeout_s=30.0,
            join_timeout_s=10.0,
        )
    )


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, bytes, str | None]] = []

    def publish(self, topic: str, body_bytes: bytes, key: str | None = None) -> None:
        self.events.append((topic, body_bytes, key))


class FakeWaiter:
    def __init__(self, answer_topics: list[str] | None = None) -> None:
        self.answer_topics = answer_topics if answer_topics is not None else []
        self.calls: list[tuple[list[str], str, float]] = []

    def wait(
        self, topics: Sequence[str], correlation_id: str, timeout_seconds: float
    ) -> list[tuple[str, dict[str, object]]]:
        self.calls.append((list(topics), correlation_id, timeout_seconds))
        return [
            (topic, {"correlation_id": correlation_id}) for topic in self.answer_topics
        ]


def _patch_main(
    monkeypatch: pytest.MonkeyPatch,
    publisher: FakePublisher,
    waiter: FakeWaiter,
    *,
    host: ModelStabilityHostOverlay | None = None,
) -> None:
    monkeypatch.setattr(
        request, "load_declared_overlay", lambda: host or _serve_overlay()
    )
    monkeypatch.setattr(request, "BusEventPublisher", lambda _serve: publisher)
    monkeypatch.setattr(request, "BusAnswerWaiter", lambda _serve: waiter)


def test_request_published_once_with_execute_false_and_waiter_asks_four_answer_topics() -> (
    None
):
    publisher = FakePublisher()
    waiter = FakeWaiter()
    cid = str(uuid.uuid4())
    exit_code, result = request.run_request(
        _serve_overlay(), publisher, waiter, wait_seconds=10.0, correlation_id=cid
    )
    # Exactly one publish on the request topic
    assert len(publisher.events) == 1
    topic, body_bytes, key = publisher.events[0]
    assert topic == TOPICS["stability_refresh_requested"]
    assert key == cid
    body = json.loads(body_bytes)
    assert body["execute"] is False
    assert body["correlation_id"] == cid
    # Waiter asked for exactly the four answer topics
    assert len(waiter.calls) == 1
    assert waiter.calls[0][0] == ANSWER_TOPICS
    assert waiter.calls[0][1] == cid
    assert waiter.calls[0][2] == 10.0
    # Result line shape
    assert result["correlation_id"] == cid
    assert exit_code == 2
    assert result["status"] == "no_answer"


def test_refused_answer_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    publisher = FakePublisher()
    cid = "fixed-correlation"
    waiter = FakeWaiter([TOPICS["stability_refresh_refused"]])
    monkeypatch.setattr(uuid, "uuid4", lambda: cid)
    _patch_main(monkeypatch, publisher, waiter)
    exit_code = request.main(["--wait-seconds", "5"])
    assert exit_code == 0
    line = json.loads(capsys.readouterr().out)
    assert line["status"] == "refused"
    assert line["correlation_id"] == cid


def test_no_answer_exits_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    publisher = FakePublisher()
    waiter = FakeWaiter()
    _patch_main(monkeypatch, publisher, waiter)
    exit_code = request.main(["--wait-seconds", "5"])
    assert exit_code == 2
    line = json.loads(capsys.readouterr().out)
    assert line["status"] == "no_answer"


def test_two_main_runs_use_different_correlation_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    publisher = FakePublisher()
    waiter = FakeWaiter()
    _patch_main(monkeypatch, publisher, waiter)
    request.main(["--wait-seconds", "5"])
    request.main(["--wait-seconds", "5"])
    assert len(publisher.events) == 2
    cid_first = json.loads(publisher.events[0][1])["correlation_id"]
    cid_second = json.loads(publisher.events[1][1])["correlation_id"]
    assert cid_first != cid_second


def test_failed_answer_exits_one_and_pin_accepted_alone_exits_zero() -> None:
    for answers, code, status in (
        ([TOPICS["stability_refresh_failed"]], 1, "failed"),
        ([TOPICS["stability_refresh_pin_accepted"]], 0, "pin_accepted"),
        (
            [
                TOPICS["stability_refresh_pin_accepted"],
                TOPICS["stability_refresh_completed"],
            ],
            0,
            "completed",
        ),
    ):
        got, line = request.run_request(
            _serve_overlay(),
            FakePublisher(),
            FakeWaiter(answers),
            wait_seconds=1.0,
            correlation_id="c",
        )
        assert (got, line["status"]) == (code, status)
