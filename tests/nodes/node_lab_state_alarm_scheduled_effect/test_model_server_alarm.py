# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared model server that stops answering raises the lab state alarm (OMN-28118, AC20).

The run goes the way the runtime builds it: the scheduled handler with the environment it is given, the real overlay
documents beside the two declarations of model servers (the endpoint registry and the local endpoints delegation routing
declares), and only the two HTTP answers (the deploy agent's and the model server's) and the alarm channels supplied by
the test. A serving machine that sleeps takes no packets, so its probe times out. What each server was asked, at which
address and within which time limit, is recorded and asserted.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnimarket.handlers.overlay_store import store_wiring
from omnimarket.models.overlay_store.model_store_backend import ModelStoreBackendSpec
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


def registry_entry(server: str) -> dict[str, str]:
    return {
        "id": server,
        "base_url": f"http://{server}.invalid:8000/v1",
        "model_id": "a-model",
        "provider": "vllm",
        "health_check_path": "/health",
    }


def routing_backend(backend_id: str, server: str) -> dict[str, str]:
    return {
        "backend_id": backend_id,
        "provider": "local",
        "tier": "local",
        "endpoint_url": f"http://{server}.invalid:8120/v1/chat/completions",
        "model_name": "a-model",
    }


def routing_document(*backends: dict[str, str]) -> dict[str, Any]:
    return {
        "schema_version": "delegation_routing_overlay.v1",
        "local_endpoints": {"backends": list(backends)},
    }


class Lab:
    """The declared model servers, the answer each one gives, what each was asked and what the operator was told."""

    def __init__(
        self,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        answers: dict[str, Answer],
        *,
        entries: list[dict[str, str]] | None = None,
        routing: dict[str, Any] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.answers = answers
        shutil.copytree(REAL_OVERLAYS, root, dirs_exist_ok=True)
        if entries is None:
            entries = [registry_entry(server) for server in answers]
        self.declare(
            root,
            "node_swarm_registry_compute",
            {"registry_schema_version": "1.0.0", "endpoints": entries},
        )
        if routing is not None:
            self.declare(root, "delegation_routing", routing)
        # The runtime's environment is the process's own; the settings read with no declared store looks there.
        monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
        agent_answers(monkeypatch, {"state": "idle"})
        self.asked: list[tuple[str, float]] = []

        def get(url: str, timeout: float) -> httpx.Response:
            self.asked.append((url, timeout))
            answer = self.answers[httpx.URL(url).host.removesuffix(".invalid")]
            if isinstance(answer, int):
                return httpx.Response(answer, request=httpx.Request("GET", url))
            raise answer("no answer")

        monkeypatch.setattr(httpx, "get", get)
        self.primary = InMemoryAlarmChannel()
        self.handler = HandlerLabStateAlarmScheduled(
            environ={"ONEX_SKILL_OVERLAY_ROOTS": str(root), **(environ or {})},
            alarm=HandlerLabStateAlarm(
                channels={
                    "slack_alerts": self.primary,
                    "floor_banner": InMemoryAlarmChannel(),
                }
            ),
        )

    @staticmethod
    def declare(root: Path, overlay_id: str, document: dict[str, Any]) -> None:
        folder = root / overlay_id
        folder.mkdir(exist_ok=True)
        (folder / "overlay.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")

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


def test_a_registry_server_is_asked_at_its_declared_health_check_within_the_time_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own_path = registry_entry("own-path")
    own_path["base_url"] += "/"
    own_path["health_check_path"] = "/ready"
    no_path = registry_entry("no-path")
    del no_path["health_check_path"]
    servers = Lab(
        tmp_path,
        monkeypatch,
        {"own-path": 200, "no-path": 200},
        entries=[own_path, no_path],
    )

    servers.run(T0)

    assert sorted(servers.asked) == [
        ("http://no-path.invalid:8000/v1/health", 10),
        ("http://own-path.invalid:8000/v1/ready", 10),
    ]


def test_a_server_routing_declares_is_asked_once_at_its_root_health_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    servers = Lab(
        tmp_path,
        monkeypatch,
        {"registered": 200, "laptop": httpx.ConnectTimeout},
        entries=[registry_entry("registered")],
        routing=routing_document(
            routing_backend("local-first", "laptop"),
            routing_backend("local-second", "laptop"),
        ),
    )

    detail = servers.run(T0)

    assert sorted(servers.asked) == [
        ("http://laptop.invalid:8120/health", 10),
        ("http://registered.invalid:8000/v1/health", 10),
    ]
    assert " model_servers=2 " in f"{detail} "
    assert servers.alarmed() == ["model_server_local_first"]


def test_a_server_both_lists_declare_is_asked_once_as_the_registry_declares_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = registry_entry("twice")
    entry["base_url"] = "http://twice.invalid:8120/v1"
    servers = Lab(
        tmp_path,
        monkeypatch,
        {"twice": 503},
        entries=[entry],
        routing=routing_document(routing_backend("local-twice", "twice")),
    )

    servers.run(T0)

    assert servers.asked == [("http://twice.invalid:8120/v1/health", 10)]
    assert servers.alarmed() == ["model_server_twice"]


def test_servers_routing_declares_are_watched_when_the_registry_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    servers = Lab(
        tmp_path,
        monkeypatch,
        {"laptop": httpx.ConnectError},
        entries=[],
        routing=routing_document(routing_backend("local-laptop", "laptop")),
    )
    (tmp_path / "node_swarm_registry_compute" / "overlay.yaml").write_text(
        "endpoints: 3\n", encoding="utf-8"
    )

    servers.run(T0)

    assert sorted(servers.alarmed()) == ["model_server_local_laptop", "model_servers"]


class _Store:
    """A settings store holding one record per overlay id; only the registered backends are replaced."""

    spec = ModelStoreBackendSpec(kind="model_server_store")

    def __init__(self, documents: dict[str, dict[str, Any]]) -> None:
        self.documents = documents

    def build(self, inputs: Mapping[str, str], secrets: Mapping[str, str]) -> Any:
        return self

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("the watch never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        document = self.documents.get(overlay_id)
        return None if document is None else {"document": document}


def test_the_settings_store_declares_both_lists_ahead_of_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _Store(
        {
            "node_swarm_registry_compute": {
                "registry_schema_version": "1.0.0",
                "endpoints": [registry_entry("stored")],
            },
            "delegation_routing": routing_document(
                routing_backend("local-stored", "stored-laptop")
            ),
        }
    )
    monkeypatch.setattr(
        store_wiring, "load_registered_backends", lambda: {store.spec.kind: store}
    )
    servers = Lab(
        tmp_path,
        monkeypatch,
        {"stored": 200, "stored-laptop": 200, "from-a-file": 200},
        entries=[registry_entry("from-a-file")],
        environ={"ONEX_SETTINGS_STORE_KIND": store.spec.kind},
    )

    servers.run(T0)

    assert sorted(servers.asked) == [
        ("http://stored-laptop.invalid:8120/health", 10),
        ("http://stored.invalid:8000/v1/health", 10),
    ]
