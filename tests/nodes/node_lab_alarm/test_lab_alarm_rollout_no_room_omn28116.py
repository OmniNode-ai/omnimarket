# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rollout-no-room condition of node_lab_alarm (OMN-28116, AC31).

A rollout whose pod finds no room on any node stays Pending with a PodScheduled condition of reason Unschedulable.
No tool sends a notice for it. The scheduler messages below are the shapes the API server gives. Names are made up.
"""

from __future__ import annotations

import json
import stat
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm as runtime
from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm_conditions as conditions
from omnimarket.nodes.node_lab_alarm.adapters.rollout_pod_adapters import (
    KubectlRolloutPodReader,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_rollout_no_room import (
    CONDITION,
    HandlerRolloutNoRoom,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_rollout_no_room import (
    EnumRolloutNoRoomOutcome,
    ModelRolloutNoRoomCommand,
    ModelRolloutNoRoomResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelLabAlarmOverlay,
    ModelRolloutNoRoomSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import RolloutPodsUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    run_rollout_no_room,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_NOW = datetime(2026, 12, 27, 18, 0, tzinfo=UTC)
_BOUND = 600.0
_CPU = (
    "0/3 nodes are available: 3 Insufficient cpu. preemption: 0/3 nodes are available."
)
_BOTH = "0/3 nodes are available: 1 Too many pods, 2 Insufficient memory."
_LISTED = (
    "0/3 nodes are available: 1 Insufficient cpu, 2 Insufficient nvidia.com/gpu, "
    "1 node(s) were unschedulable."
)
_TAINT = "0/3 nodes are available: 3 node(s) had untolerated taint {a: b}."


def _pod(
    deployment: str,
    *,
    suffix: str = "abc12",
    age: float = 3600,
    message: str | None = _CPU,
    owner: str = "ReplicaSet",
    namespace: str = "lab-apps",
) -> dict[str, Any]:
    """One pod of a Deployment; a None message is a pod the scheduler has placed."""
    since = (_NOW - timedelta(seconds=age)).strftime("%Y-%m-%dT%H:%M:%SZ")
    condition: dict[str, Any] = {
        "type": "PodScheduled",
        "status": "True",
        "lastTransitionTime": since,
    }
    if message is not None:
        condition |= {"status": "False", "reason": "Unschedulable", "message": message}
    return {
        "metadata": {
            "name": f"{deployment}-{suffix}-x1",
            "namespace": namespace,
            "labels": {"pod-template-hash": suffix},
            "ownerReferences": [{"kind": owner, "name": f"{deployment}-{suffix}"}],
        },
        "status": {
            "phase": "Running" if message is None else "Pending",
            "conditions": [condition],
        },
    }


def _pods(*pods: dict[str, Any]) -> str:
    return json.dumps({"items": list(pods)})


class _Reader:
    """Serves a recorded pod list; a None list refuses to be read."""

    def __init__(self, document: str | None) -> None:
        self.document = document

    def read_pods(self, kubectl_command: Sequence[str], timeout: float) -> str:
        if self.document is None:
            raise RolloutPodsUnreadableError("pod list fixture is unreadable")
        return self.document


class _Rig:
    def __init__(self, document: str | None) -> None:
        self.reader = _Reader(document)
        self.channel = InMemoryAlarmChannel()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (
                        _SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml"
                    ).read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: _NOW,
        )
        self.handler = HandlerRolloutNoRoom(
            settings=ModelRolloutNoRoomSettings(
                kubectl_command=("kubectl",),
                unschedulable_bound_seconds=_BOUND,
                timeout_seconds=30,
            ),
            reader=self.reader,
            clock=lambda: _NOW,
            delivery=delivery,
        )

    def run(self, *, write: bool = True) -> ModelRolloutNoRoomResult:
        return self.handler.handle(
            ModelRolloutNoRoomCommand(correlation_id="room-1", write=write)
        )


@pytest.mark.parametrize(
    ("message", "short"),
    [
        (_CPU, "short of cpu;"),
        (_BOTH, "short of pods, memory;"),
        (_LISTED, "short of cpu, nvidia.com/gpu;"),
    ],
)
def test_the_alarm_names_the_deployment_and_the_short_resource(
    message: str, short: str
) -> None:
    rig = _Rig(_pods(_pod("web", message=message), _pod("api", message=None)))
    result = rig.run()
    assert result.outcome is EnumRolloutNoRoomOutcome.ALARM
    (line,) = result.alarms
    assert line.startswith(f"lab-apps/web: {short}")
    assert len(rig.channel.posts) == 1


def test_a_reason_that_names_no_resource_says_so() -> None:
    result = _Rig(_pods(_pod("web", message=_TAINT))).run()
    (line,) = result.alarms
    assert "no short resource named" in line
    assert "untolerated taint" in line


def test_two_pods_of_one_rollout_are_one_alarm() -> None:
    rig = _Rig(_pods(_pod("web"), _pod("web", suffix="def34", message=_BOTH)))
    result = rig.run()
    (line,) = result.alarms
    assert line.startswith("lab-apps/web: short of cpu, pods, memory")


@pytest.mark.parametrize(
    "pod",
    [_pod("web", age=_BOUND - 1), _pod("job", owner="Job"), _pod("web", message=None)],
)
def test_a_pod_inside_the_bound_or_of_no_rollout_does_not_alarm(
    pod: dict[str, Any],
) -> None:
    result = _Rig(_pods(pod)).run()
    assert result.outcome is EnumRolloutNoRoomOutcome.OK
    assert result.alarms == ()


def test_raised_once_and_cleared_when_the_pod_is_placed() -> None:
    rig = _Rig(_pods(_pod("web")))
    rig.run()
    rig.run()
    assert len(rig.channel.posts) == 1
    rig.reader.document = _pods(_pod("web", message=None))
    assert rig.run().outcome is EnumRolloutNoRoomOutcome.OK
    rig.reader.document = _pods(_pod("web"))
    rig.run()
    assert len(rig.channel.posts) == 2


def test_a_new_pod_still_inside_the_bound_does_not_clear_the_episode() -> None:
    rig = _Rig(_pods(_pod("web")))
    rig.run()
    rig.reader.document = _pods(_pod("web", suffix="def34", age=5))
    rig.run()
    rig.reader.document = _pods(_pod("web", suffix="def34"))
    rig.run()
    assert len(rig.channel.posts) == 1


def test_a_placed_rollout_clears_while_another_waits_inside_the_bound() -> None:
    rig = _Rig(_pods(_pod("web")))
    rig.run()
    rig.reader.document = _pods(_pod("web", message=None), _pod("api", age=5))
    rig.run()
    rig.reader.document = _pods(_pod("web"))
    rig.run()
    assert len(rig.channel.posts) == 2


@pytest.mark.parametrize(
    "document",
    [None, "", "not json", '{"kind": "Status"}', _pods({"metadata": {}})],
)
def test_an_unread_pod_list_is_never_ok_and_clears_nothing(
    document: str | None,
) -> None:
    rig = _Rig(_pods(_pod("web")))
    rig.run()
    rig.reader.document = document
    assert rig.run().outcome is EnumRolloutNoRoomOutcome.INDETERMINATE
    rig.reader.document = _pods(_pod("web"))
    rig.run()
    assert len(rig.channel.posts) == 1


def test_a_probe_delivers_nothing() -> None:
    rig = _Rig(_pods(_pod("web")))
    assert rig.run(write=False).outcome is EnumRolloutNoRoomOutcome.ALARM
    assert rig.channel.posts == []


def test_the_contract_routes_and_schedules_the_condition() -> None:
    contract = yaml.safe_load(
        (_SRC / "node_lab_alarm/contract.yaml").read_text(encoding="utf-8")
    )
    topics = load_topics()
    for role in ("started", "completed", "failed"):
        assert (
            topics[f"rollout_no_room_run_{role}"]
            in contract["externally_consumed_topics"]
        )
    assert "rollout_no_room_requested" in contract["topics"]
    rows = [r for r in contract["alarm_sources"] if r["condition"] == CONDITION]
    assert [(r["severity"], r["posts_via"]) for r in rows] == [("page", "router")]
    assert "rollout-no-room" in SCHEDULABLE_VERBS
    result = _Rig(_pods()).run()
    assert [t for t, _ in events_for(result, topics)] == [
        topics["rollout_no_room_run_started"],
        topics["rollout_no_room_run_completed"],
    ]


def test_the_verb_prints_the_reading_and_exits_by_outcome() -> None:
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load(
            (_SRC / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
        )
    )
    lines: list[str] = []
    code = run_rollout_no_room(
        "rollout-no-room",
        overlay=overlay,
        handler=_Rig(_pods(_pod("web"))).handler,
        out=lines.append,
    )
    assert code == 2
    assert any(line.startswith("ALARM lab-apps/web: ") for line in lines)


def test_the_scheduled_verb_posts_through_the_handler_it_builds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(_pods(_pod("web", age=365 * 24 * 3600)))
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load(
            (_SRC / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
        )
    )
    monkeypatch.setitem(
        conditions._ROLLOUT_POD_READERS, overlay.bus.backend, lambda: rig.reader
    )
    monkeypatch.setattr(
        conditions, "_delivery_for", lambda _: vars(rig.handler)["_delivery"]
    )
    conditions.run_condition_verb("rollout-no-room", "", overlay=overlay)
    assert len(rig.channel.posts) == 1


def test_the_verbs_on_the_runtime_backend_read_the_cluster_and_only_the_run_posts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the command line: the overlay picks the reader; only kubectl and the channel stand in."""
    pod_list = tmp_path / "pods.json"
    pod_list.write_text(_pods(_pod("web", age=365 * 24 * 3600)), encoding="utf-8")
    kubectl = tmp_path / "kubectl"
    kubectl.write_text('#!/bin/sh\ncat "$(dirname "$0")/pods.json"\n', encoding="utf-8")
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IXUSR)
    raw = yaml.safe_load(
        (_SRC / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
    )
    raw["bus"]["backend"] = "runtime"
    raw["rollout_no_room"]["kubectl_command"] = [str(kubectl)]
    overlay = ModelLabAlarmOverlay.model_validate(raw)
    rig = _Rig(None)
    monkeypatch.setattr(runtime, "load_overlay", lambda: overlay)
    monkeypatch.setattr(
        conditions, "_delivery_for", lambda _: vars(rig.handler)["_delivery"]
    )

    assert runtime.main(["rollout-no-room-probe"]) == 2
    assert rig.channel.posts == []
    assert runtime.main(["rollout-no-room"]) == 2
    assert len(rig.channel.posts) == 1


def test_the_real_reader_reads_every_namespace_through_the_prefix(
    tmp_path: Path,
) -> None:
    fake = tmp_path / "kubectl"
    fake.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    reader = KubectlRolloutPodReader()
    assert (
        reader.read_pods((str(fake),), 30).strip()
        == "get pods --all-namespaces -o json"
    )
    with pytest.raises(RolloutPodsUnreadableError):
        reader.read_pods((str(tmp_path / "absent"),), 30)
