# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared model server that stops answering raises the lab state alarm (OMN-28118, AC20).

The run goes the way the runtime builds it: the default constructor of the scheduled handler, the real overlay documents
beside a declared endpoint registry, and only the two HTTP answers (the deploy agent's and the model server's) and the
alarm channels supplied by the test. A serving machine that sleeps takes no packets, so its probe times out.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml

from omnimarket.nodes.node_lab_state_alarm_effect.handlers.channels import (
    InMemoryAlarmChannel,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.handler_lab_state_alarm import (
    HandlerLabStateAlarm,
)
from omnimarket.nodes.node_lab_state_alarm_scheduled_effect.handlers.handler_lab_state_alarm_scheduled import (
    HandlerLabStateAlarmScheduled,
)
from tests.nodes.node_lab_state_alarm_scheduled_effect.test_runtime_lab_verdict_source import (
    REAL_OVERLAYS,
    T0,
    agent_answers,
    tick,
)

pytestmark = pytest.mark.unit

# The alarm schedule's declared run interval in the real overlay.
INTERVAL = timedelta(seconds=300)
Answer = int | type[Exception]

SILENT: dict[str, Answer] = {
    "asleep_with_the_lid_shut": httpx.ConnectTimeout,
    "accepts_and_never_answers": httpx.ReadTimeout,
    "connection_refused_or_no_route": httpx.ConnectError,
    "answers_503": 503,
}


class Lab:
    """One declared endpoint registry, the answer each server gives, and what the operator's channel received."""

    def __init__(
        self,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        answers: dict[str, Answer],
    ) -> None:
        self.answers = answers
        shutil.copytree(REAL_OVERLAYS, root, dirs_exist_ok=True)
        registry = root / "node_swarm_registry_compute"
        registry.mkdir()
        (registry / "overlay.yaml").write_text(
            yaml.safe_dump(
                {
                    "registry_schema_version": "1.0.0",
                    "endpoints": [
                        {
                            "id": server,
                            "base_url": f"http://{server}.invalid:8000/v1",
                            "model_id": "a-model",
                            "provider": "vllm",
                            "health_check_path": "/health",
                        }
                        for server in answers
                    ],
                }
            ),
            encoding="utf-8",
        )
        agent_answers(monkeypatch, {"state": "idle"})

        def get(url: str, timeout: float) -> httpx.Response:
            answer = self.answers[httpx.URL(url).host.removesuffix(".invalid")]
            if isinstance(answer, int):
                return httpx.Response(answer, request=httpx.Request("GET", url))
            raise answer("no answer")

        monkeypatch.setattr(httpx, "get", get)
        self.primary = InMemoryAlarmChannel()
        self.handler = HandlerLabStateAlarmScheduled(
            environ={"ONEX_SKILL_OVERLAY_ROOTS": str(root)},
            alarm=HandlerLabStateAlarm(
                channels={
                    "slack_alerts": self.primary,
                    "floor_banner": InMemoryAlarmChannel(),
                }
            ),
        )

    def run(self, at: datetime) -> str:
        event = self.handler.handle(tick(at))
        assert event is not None
        assert event.outcome == "completed", event.detail
        return event.detail

    def alarmed(self) -> list[str]:
        return [alarm.source_id for alarm in self.primary.sent]


@pytest.fixture
def lab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[dict[str, Answer]], Lab]:
    return lambda answers: Lab(tmp_path, monkeypatch, answers)


@pytest.mark.parametrize("silence", SILENT.values(), ids=SILENT.keys())
def test_a_declared_server_that_stops_answering_raises_one_alarm(
    lab: Callable[[dict[str, Answer]], Lab], silence: Answer
) -> None:
    servers = lab({"serving-one": 200, "serving-two": 200})
    assert servers.run(T0).startswith("raised=0 ")
    servers.answers["serving-two"] = silence

    detail = servers.run(T0 + INTERVAL)

    assert detail.startswith("raised=1 "), detail
    assert servers.alarmed() == ["model_server_serving_two"]
    assert "serving-two" in servers.primary.sent[0].detail


def test_a_silent_server_is_not_raised_again_and_clears_when_it_answers(
    lab: Callable[[dict[str, Answer]], Lab],
) -> None:
    servers = lab({"sleeper": httpx.ConnectTimeout})
    assert servers.run(T0).startswith("raised=1 ")
    assert servers.run(T0 + INTERVAL).startswith("raised=0 escalated=0 cleared=0 ")

    servers.answers["sleeper"] = 200

    assert servers.run(T0 + 2 * INTERVAL).startswith("raised=0 escalated=0 cleared=1 ")
    assert servers.alarmed() == ["model_server_sleeper"]


@pytest.mark.parametrize("status", [200, 401, 404])
def test_a_server_that_answers_raises_nothing(
    lab: Callable[[dict[str, Answer]], Lab], status: int
) -> None:
    servers = lab({"awake": status})

    assert servers.run(T0).startswith("raised=0 ")
    assert servers.alarmed() == []


def test_the_run_counts_the_declared_servers_it_asked(
    lab: Callable[[dict[str, Answer]], Lab],
) -> None:
    servers = lab({"serving-one": 200, "serving-two": httpx.ConnectTimeout})

    assert " model_servers=2 " in f"{servers.run(T0)} "


def test_a_declared_list_that_cannot_be_read_is_an_alarm_not_a_quiet_run(
    lab: Callable[[dict[str, Answer]], Lab], tmp_path: Path
) -> None:
    servers = lab({"serving-one": 200})
    declared = tmp_path / "node_swarm_registry_compute" / "overlay.yaml"
    readable = declared.read_text(encoding="utf-8")
    declared.write_text("endpoints: 3\n", encoding="utf-8")

    assert servers.run(T0).startswith("raised=1 ")
    assert servers.alarmed() == ["model_servers"]

    declared.write_text(readable, encoding="utf-8")

    assert servers.run(T0 + INTERVAL).startswith("raised=0 escalated=0 cleared=1 ")
