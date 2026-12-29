# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The unit's own program sends its goal judgments on the bus (OMN-20866).

The overlay's ``goal_judged_publisher`` picks the publisher: ``journal`` only appends to the
event journal, ``bus`` journals and sends each judgment, waiting for the broker's
acknowledgement. Every run here is the node's own ``main``; only the bus and the goal rule's
ticket reads are stood in.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store import bus_opener
from omnimarket.models.goal_scope_admission import (
    ModelGoalCandidate,
    ModelGoalScopeAdmissionRequest,
    ModelGoalScopeAdmissionResult,
    ModelGoalTicketRule,
    ModelTicketFacts,
)
from omnimarket.nodes.node_goal_scope_admission_compute.handlers.handler_goal_scope_admission import (
    HandlerGoalScopeAdmission,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect import (
    runtime_watcher_facts,
)
from omnimarket.topic_namespace import apply_topic_namespace

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.pr-landing-goal-judged.v1"
WRITTEN = "onex.evt.omnimarket.pr-landing-watcher-facts-written.v1"
FAILED = "onex.evt.omnimarket.pr-landing-watcher-facts-failed.v1"
KEY = "goal_judged_publisher"


class _Goal:
    def __init__(self, **_kwargs: object) -> None:
        pass

    def declared_write_logins(self) -> frozenset[str]:
        return frozenset()

    def admission_request(
        self, candidates: dict[str, ModelGoalCandidate]
    ) -> ModelGoalScopeAdmissionRequest:
        return ModelGoalScopeAdmissionRequest(
            candidates=candidates,
            rule=ModelGoalTicketRule(
                roots=frozenset({"OMN-1"}),
                endpoint="https://linear.invalid/graphql",
                cache_seconds=60,
                reads_per_tick=10,
                read_timeout_seconds=5,
                max_depth=3,
            ),
            ticket_facts={
                "OMN-2": ModelTicketFacts(parent="OMN-1"),
                "OMN-3": ModelTicketFacts(parent=None),
            },
        )

    def admit(
        self, request: ModelGoalScopeAdmissionRequest
    ) -> ModelGoalScopeAdmissionResult:
        return HandlerGoalScopeAdmission().handle(request)


class _Bus:
    """Records a send only once its acknowledgement has been awaited."""

    def __init__(self, fail: bool = False) -> None:
        self.acked: list[tuple[str, bytes, dict[str, Any]]] = []
        self.opened: list[dict[str, object]] = []
        self.fail = fail

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        await asyncio.sleep(0)
        if self.fail:
            raise TimeoutError("no acknowledgement from the broker")
        self.acked.append((topic, key, json.loads(value)))


def _stand_in_bus(monkeypatch: pytest.MonkeyPatch, fail: bool = False) -> _Bus:
    bus = _Bus(fail)

    @asynccontextmanager
    async def _open(**kwargs: object) -> AsyncIterator[_Bus]:
        bus.opened.append(kwargs)
        yield bus

    monkeypatch.setattr(bus_opener, "open_lane_bus", _open)
    monkeypatch.setattr(runtime_watcher_facts, "LiveGoalAdmissionSource", _Goal)
    return bus


def _entry(number: int, ticket: str) -> dict[str, object]:
    return {
        "facts": {
            "repo": "omnimemory",
            "number": number,
            "state": "OPEN",
            "head_sha": str(number) * 40,
            "base": "dev",
            "title": f"fix({ticket}): change",
            "body": "",
            "author": "someone",
            "created_at": "2026-11-01T00:00:00Z",
        }
    }


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    settings: dict[str, object],
) -> tuple[int, dict[str, Any]]:
    """One pass of the unit's program over two judged pull requests."""
    (tmp_path / "state.json").write_text(
        json.dumps(
            {
                "last_tick": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "prs": {"a": _entry(1, "OMN-2"), "b": _entry(2, "OMN-3")},
            }
        ),
        encoding="utf-8",
    )
    overlay: dict[str, object] = {
        "backend": "file",
        "repositories": ["omnimemory"],
        "owner": "OmniNode-ai",
        "unclassified_red_class": "product",
        "written_topic": WRITTEN,
        "failed_topic": FAILED,
        "goal_judged_topic": TOPIC,
        "floor_piece": 9,
        "watcher_max_age_seconds": 900,
        "watcher_state_path": str(tmp_path / "state.json"),
        "facts_path": str(tmp_path / "facts.json"),
        "emission_journal": str(tmp_path / "emissions.jsonl"),
        **settings,
    }
    root = tmp_path / "root" / "node_pr_landing_watcher_facts_effect"
    root.mkdir(parents=True)
    (root / "overlay.yaml").write_text(yaml.safe_dump(overlay), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "root"))
    code = runtime_watcher_facts.main([])
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def _journal(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "watcher-facts-events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_goal_judged_sent_over_the_bus_once_per_judged_pull_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus = _stand_in_bus(monkeypatch)
    code, line = _run(
        tmp_path,
        monkeypatch,
        capsys,
        {KEY: "bus", "bootstrap_servers": "broker.invalid:9092"},
    )
    assert (code, line["status"]) == (0, "written"), line
    assert [topic for topic, _, _ in bus.acked] == [apply_topic_namespace(TOPIC)] * 2
    assert {(e["pr_number"], e["verdict"]) for _, _, e in bus.acked} == {
        (1, "admitted"),
        (2, "held"),
    }
    assert {key for _, key, _ in bus.acked} == {line["correlation_id"].encode()}
    assert bus.opened[0]["kafka_bootstrap"] == "broker.invalid:9092"
    journalled = [r["event"] for r in _journal(tmp_path) if r["topic"] == TOPIC]
    assert journalled == [event for _, _, event in bus.acked]
    assert [r["topic"] for r in _journal(tmp_path)][-1] == WRITTEN


def test_goal_judged_sent_over_the_bus_uses_the_declared_lane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus = _stand_in_bus(monkeypatch)
    code, line = _run(
        tmp_path,
        monkeypatch,
        capsys,
        {KEY: "bus", "bus_lane": "dev", "workspace_root": str(tmp_path)},
    )
    assert code == 0, line
    assert (bus.opened[0]["lane"], bus.opened[0]["root"]) == ("dev", tmp_path)


def test_goal_judged_sent_over_the_bus_not_by_the_journal_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus = _stand_in_bus(monkeypatch)
    code, line = _run(tmp_path, monkeypatch, capsys, {KEY: "journal"})
    assert code == 0, line
    assert bus.opened == []
    assert [r["topic"] for r in _journal(tmp_path)].count(TOPIC) == 2


@pytest.mark.parametrize(
    ("settings", "named"),
    [
        ({}, KEY),
        ({KEY: "kafka"}, KEY),
        ({KEY: ["bus"]}, KEY),
        ({KEY: None}, KEY),
        ({KEY: "bus"}, "bootstrap_servers"),
        ({KEY: "bus", "bus_lane": "dev"}, "workspace_root"),
        (
            {KEY: "bus", "bootstrap_servers": "b.invalid:1", "goal_judged_topic": None},
            "goal_judged_topic",
        ),
    ],
)
def test_goal_judged_sent_over_the_bus_refuses_an_unreadable_setting_by_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    settings: dict[str, object],
    named: str,
) -> None:
    bus = _stand_in_bus(monkeypatch)
    code, line = _run(tmp_path, monkeypatch, capsys, settings)
    assert (code, line["status"]) == (3, "overlay_refused"), line
    assert named in line["detail"]
    assert bus.opened == []
    assert _journal(tmp_path) == []
    assert not (tmp_path / "facts.json").exists()


def test_goal_judged_sent_over_the_bus_without_acknowledgement_is_not_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _stand_in_bus(monkeypatch, fail=True)
    code, line = _run(
        tmp_path,
        monkeypatch,
        capsys,
        {KEY: "bus", "bootstrap_servers": "broker.invalid:9092"},
    )
    assert (code, line["status"]) == (1, "failed"), line
    assert line["failure_reason"] == "goal_unpublished"
    topics = [r["topic"] for r in _journal(tmp_path)]
    assert FAILED in topics
    assert WRITTEN not in topics
    assert not (tmp_path / "facts.json").exists()
