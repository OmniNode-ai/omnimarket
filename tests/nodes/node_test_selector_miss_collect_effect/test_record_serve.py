# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve tick answers publish_attribution_record: the sender's command becomes one check run on the tested head.

Each pass builds new handlers over the same state directory, as each tick is a new process.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.delegated_test_loop.lab_run_bus import envelope_bytes_for
from omnimarket.models.model_gateway_node_skew import GatewayReadError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelGithubGatewayRequest,
)
from omnimarket.models.model_repo_write_io import (
    EnumRepoWriteOperation,
    ModelRepoWriteRequest,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.file_alarm_store import (
    FileAlarmStore,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.inmemory_adapters import (
    InMemoryAlarmReceiver,
    InMemoryNightlyGateway,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.handlers import (
    HandlerCollectNightly,
    HandlerFileRecordStore,
    HandlerPublishAttributionRecord,
    HandlerRecordCheckRun,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_attribution_record import (
    ModelPublishedAttributionRecord,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_collect_serve import (
    ModelRecordWriteRoute,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_miss_collect import (
    ModelCollectServeOverlay,
    ModelMissCollectSettings,
    load_policy,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.ports import (
    ProtocolGatewayRead,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.runtime_collect_serve import (
    load_routes,
    record_container,
    run_once,
)
from tests.nodes.node_test_selector_miss_collect_effect.test_attribution_record import (
    HEAD,
    NOW,
    OVERLAY,
    REPO,
    SLOT,
    _night,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
SENDER_CONTRACT = (
    NODES / "node_test_selector_nightly_sender_scheduled_effect" / "contract.yaml"
)


def _serve(state: Path) -> ModelCollectServeOverlay:
    return ModelCollectServeOverlay(
        bus_lane="dev",
        workspace_root=str(state),
        consumer_group="local.example.consume.v1.h1",
        max_records=10,
        read_timeout_s=20.0,
        join_timeout_s=15.0,
        commit_clone=str(state),
        state_dir=str(state),
    )


@contextlib.asynccontextmanager
async def _no_bus() -> Any:
    yield None


class _GitHub:
    """The check runs on the tested commit, read by the gateway node and created by the write node."""

    def __init__(self) -> None:
        self.check_runs: list[ModelRepoWriteRequest] = []
        self.refuse_writes = 0
        self.fail_reads = False

    def read(self, request: ModelGithubGatewayRequest) -> ModelCommitCheckRunsResult:
        assert request.operation is EnumGithubGatewayOperation.COMMIT_CHECK_RUNS
        if self.fail_reads:
            raise GatewayReadError("no answer")
        found = [
            ModelCheckRun(id=n + 1, name=r.name or "", status="completed")
            for n, r in enumerate(self.check_runs)
            if r.name == request.check_name and r.head_sha == request.head_sha
        ]
        return ModelCommitCheckRunsResult(
            repo=request.repo,
            head_sha=request.head_sha or "",
            check_name=request.check_name,
            total_count=len(found),
            truncated=False,
            check_runs=found,
        )

    async def call(
        self, *, request: ModelRepoWriteRequest, **_: object
    ) -> SimpleNamespace:
        """The write node's caller: one check_run_create in, its terminal out."""
        if self.refuse_writes:
            self.refuse_writes -= 1
            return SimpleNamespace(failed=True, payload={"outcome": "failed"})
        self.check_runs.append(request)
        return SimpleNamespace(failed=False, payload={"outcome": "completed"})


class _Bus:
    """One command per topic; answers are kept by topic."""

    def __init__(self) -> None:
        self.commands: dict[str, list[str]] = {}
        self.answers: dict[str, dict[str, Any]] = {}

    def read(self, topic: str) -> list[str]:
        return self.commands.pop(topic, [])

    def publish(self, topic: str, body: bytes, key: str | None = None) -> None:
        self.answers[topic] = json.loads(body)["payload"]

    def send(self, topic: str, payload: dict[str, Any]) -> None:
        self.commands[topic] = [
            envelope_bytes_for(topic, payload, uuid.uuid4()).decode()
        ]


class _Lab:
    def __init__(
        self,
        state: Path,
        night: InMemoryNightlyGateway | None = None,
        **over: Any,
    ) -> None:
        self.state = state
        self.night = night or _night()
        self.settings = ModelMissCollectSettings.load({**OVERLAY, **over})
        self.github = _GitHub()
        self.bus = _Bus()

    def container(self) -> ModelONEXContainer:
        """A container holding what record_container registers, with GitHub behind the reader and the caller."""
        container = ModelONEXContainer()
        route = ModelRecordWriteRoute(
            open_bus=_no_bus, caller=lambda _bus: self.github, timeout_s=1.0
        )
        for interface, instance in (
            (ModelCollectServeOverlay, _serve(self.state)),
            (cast("type", ProtocolGatewayRead), self.github),
            (ModelRecordWriteRoute, route),
        ):
            run_coro_sync(
                container.service_registry.register_instance(interface, instance)
            )
        return container

    def tick(self) -> Any:
        policy, alarms = load_policy(), FileAlarmStore(self.state)
        return run_once(
            HandlerCollectNightly(
                settings=self.settings,
                policy=policy,
                gateway=self.night,
                store=alarms,
                receiver=InMemoryAlarmReceiver(),
            ),
            self.bus,
            self.bus,
            HandlerPublishAttributionRecord(
                settings=self.settings,
                policy=policy,
                night=self.night,
                alarms=alarms,
                records=HandlerFileRecordStore(self.container()),
                gateway=HandlerRecordCheckRun(self.container()),
            ),
        )

    def collect(self) -> dict[str, Any]:
        route = load_routes()[0]
        command_topic, terminal_topic = route.command_topic, route.terminal_topic
        self.bus.send(
            command_topic, {"slot_date": SLOT.isoformat(), "now": NOW.isoformat()}
        )
        self.tick()
        return self.bus.answers[terminal_topic]

    def publish(self, collected: dict[str, Any]) -> Any:
        """The command as the nightly sender builds it, then one pass."""
        self.bus.send(
            load_routes()[1].command_topic,
            {
                "slot_date": SLOT.isoformat(),
                "now": NOW.isoformat(),
                "collect_result": collected,
                "selector_version": "1.0.0",
                "policy_version": "7",
                "stage_entry_counted": 0,
            },
        )
        return self.tick()

    def answer(self) -> dict[str, Any]:
        return self.bus.answers[load_routes()[1].terminal_topic]


def test_served_record_route_is_the_one_the_sender_sends_and_awaits() -> None:
    sends = yaml.safe_load(SENDER_CONTRACT.read_text(encoding="utf-8"))["command_sends"]
    sent = next(s for s in sends if s["operation"] == "publish_attribution_record")
    route = load_routes()[1]
    assert route.command_topic == sent["command_topic"]
    assert route.terminal_topic == sent["terminal_topic"]


def test_served_publish_writes_one_check_run_holding_only_the_record(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    evidence = lab.publish(lab.collect())
    assert (evidence.answered, evidence.failed) == (1, 0)
    assert lab.answer()["status"] == "published"
    (written,) = lab.github.check_runs
    assert written.operation is EnumRepoWriteOperation.CHECK_RUN_CREATE
    assert (written.repo, written.head_sha) == (REPO, HEAD)
    assert written.name == f"nightly-attribution:{SLOT.isoformat()}"
    assert written.conclusion == "success"
    assert written.output is not None
    record = json.loads(written.output.summary)
    assert set(record) == set(ModelPublishedAttributionRecord.model_fields)


def test_served_publish_rerun_over_the_same_night_writes_nothing_more(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    collected = lab.collect()
    lab.publish(collected)
    lab.publish(collected)
    assert lab.answer()["status"] == "already_published"
    assert len(lab.github.check_runs) == 1


def test_served_publish_keeps_a_refused_write_pending_and_delivers_it_once(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    collected = lab.collect()
    lab.github.refuse_writes = 1
    lab.publish(collected)
    assert lab.answer()["status"] == "write_pending"
    assert lab.github.check_runs == []
    lab.publish(collected)
    assert lab.answer()["status"] == "published"
    assert len(lab.github.check_runs) == 1


def test_served_publish_after_a_crash_past_the_write_finds_the_check_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _Lab(tmp_path)
    collected = lab.collect()

    def _crash(*_: object) -> None:
        raise RuntimeError("crash")

    with monkeypatch.context() as crash:
        crash.setattr(HandlerFileRecordStore, "mark_published", _crash)
        assert lab.publish(collected).failed == 1
    lab.publish(collected)
    assert len(lab.github.check_runs) == 1
    assert HandlerFileRecordStore(record_container(_serve(tmp_path))).is_published(
        REPO, SLOT
    )


def test_served_publish_writes_nothing_while_the_check_runs_cannot_be_read(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    collected = lab.collect()
    lab.github.fail_reads = True
    lab.publish(collected)
    assert lab.answer()["status"] == "write_pending"
    assert lab.github.check_runs == []


def test_served_publish_refuses_a_repository_that_is_not_public(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, public_repositories=[])
    evidence = lab.publish(lab.collect())
    assert evidence.failed == 1
    assert lab.github.check_runs == []
    assert (
        HandlerFileRecordStore(record_container(_serve(tmp_path))).unpublished() == ()
    )


def test_served_publish_of_an_incomplete_night_says_incomplete(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, _night(artifacts=load_policy().nightly_shard_count - 1))
    collected = lab.collect()
    assert collected["status"] == "collected"
    lab.publish(collected)
    (written,) = lab.github.check_runs
    assert written.conclusion != "success"
    assert written.output is not None
    record = ModelPublishedAttributionRecord.model_validate_json(written.output.summary)
    assert record.status.value == "incomplete"
    assert not record.clean


def test_served_handlers_resolve_from_the_serve_container(tmp_path: Path) -> None:
    container = record_container(_serve(tmp_path))
    assert HandlerFileRecordStore(container).unpublished() == ()
    assert HandlerRecordCheckRun(container) is not None
