# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node-unreachable condition of node_lab_alarm (OMN-27589, AC16).

A lab worker lost its agent tunnel and stayed Ready for hours while every exec and log read into its pods answered 502.
The condition reads each Ready node's kubelet through the API server proxy. The error texts below are the two shapes the
API server gives for a node it cannot reach, and the two shapes in which the read itself could not be made. Node names
are made up.
"""

from __future__ import annotations

import json
import stat
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.node_kubelet_adapters import (
    KubectlNodeKubeletReader,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_node_unreachable import (
    CONDITION,
    HandlerNodeUnreachable,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_node_unreachable import (
    EnumNodeUnreachableOutcome,
    ModelKubeletRead,
    ModelNodeUnreachableCommand,
    ModelNodeUnreachableResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelLabAlarmOverlay,
    ModelNodeUnreachableSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import NodeKubeletUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    run_node_unreachable,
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
_OK = ModelKubeletRead(returncode=0, stdout="ok", stderr="")
_BAD_GATEWAY = ModelKubeletRead(
    returncode=1,
    stdout="",
    stderr="Error from server: error trying to reach service: proxy error from 127.0.0.1:6443 "
    "while dialing 192.0.2.7:10250, code 502: 502 Bad Gateway",
)
_DIAL = ModelKubeletRead(
    returncode=1,
    stdout="",
    stderr="Error from server: error trying to reach service: dial tcp 192.0.2.7:10250: connect: no route to host",
)
_FORBIDDEN = ModelKubeletRead(
    returncode=1,
    stdout="",
    stderr='Error from server (Forbidden): nodes "node-b" is forbidden: User "reader" cannot get resource '
    '"nodes/proxy" in API group "" at the cluster scope',
)
_API_DOWN = ModelKubeletRead(
    returncode=1,
    stdout="",
    stderr="Unable to connect to the server: dial tcp 192.0.2.1:6443: connect: connection refused",
)


def _nodes(**ready: str) -> str:
    return json.dumps(
        {
            "items": [
                {
                    "metadata": {"name": name.replace("_", "-")},
                    "status": {"conditions": [{"type": "Ready", "status": status}]},
                }
                for name, status in ready.items()
            ]
        }
    )


_THREE = _nodes(node_a="True", node_b="True", node_c="Unknown")


class _Reader:
    """Serves a recorded node list and one recorded read per node; a None list refuses to be read."""

    def __init__(self, nodes: str | None, reads: dict[str, ModelKubeletRead]) -> None:
        self.nodes = nodes
        self.reads = dict(reads)
        self.asked: list[str] = []

    def read_nodes(self, kubectl_command: Sequence[str], timeout: float) -> str:
        if self.nodes is None:
            raise NodeKubeletUnreadableError("node list fixture is unreadable")
        return self.nodes

    def read_kubelet_health(
        self, kubectl_command: Sequence[str], node: str, timeout: float
    ) -> ModelKubeletRead:
        if node not in self.asked:
            self.asked.append(node)
        return self.reads[node]


class _Rig:
    def __init__(
        self,
        reads: dict[str, ModelKubeletRead],
        nodes: str | None = _THREE,
    ) -> None:
        self.reader = _Reader(nodes, reads)
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        self.state = InMemoryDeliveryState()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (
                        _SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml"
                    ).read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.ledger,
            state=self.state,
            clock=lambda: datetime(2026, 12, 24, 17, 0, tzinfo=UTC),
        )
        self.handler = HandlerNodeUnreachable(
            settings=ModelNodeUnreachableSettings(
                kubectl_command=("kubectl",), timeout_seconds=30
            ),
            reader=self.reader,
            delivery=delivery,
        )

    def run(self, *, write: bool = True) -> ModelNodeUnreachableResult:
        return self.handler.handle(
            ModelNodeUnreachableCommand(correlation_id="node-1", write=write)
        )


@pytest.mark.parametrize("answer", [_BAD_GATEWAY, _DIAL])
def test_one_alarm_names_the_ready_node_from_the_live_list(
    answer: ModelKubeletRead,
) -> None:
    rig = _Rig({"node-a": _OK, "node-b": answer})
    result = rig.run()
    assert result.outcome is EnumNodeUnreachableOutcome.ALARM
    assert [line.partition(": ")[0] for line in result.alarms] == ["node-b"]
    assert len(rig.channel.posts) == 1
    # The node that is not Ready is never read: the Ready status already says it.
    assert rig.reader.asked == ["node-a", "node-b"]


def test_the_alarm_is_raised_once_and_a_successful_read_clears_it() -> None:
    rig = _Rig({"node-a": _OK, "node-b": _DIAL})
    rig.run()
    rig.run()
    assert len(rig.channel.posts) == 1
    rig.reader.reads["node-b"] = _OK
    healed = rig.run()
    assert healed.outcome is EnumNodeUnreachableOutcome.OK
    assert healed.alarms == ()
    rig.reader.reads["node-b"] = _DIAL
    rig.run()
    assert len(rig.channel.posts) == 2


def test_one_node_clears_while_another_stays_in_alarm() -> None:
    rig = _Rig({"node-a": _DIAL, "node-b": _DIAL})
    rig.run()
    rig.reader.reads["node-a"] = _OK
    rig.run()
    rig.reader.reads["node-a"] = _DIAL
    rig.run()
    assert len(rig.channel.posts) == 3


@pytest.mark.parametrize("answer", [_FORBIDDEN, _API_DOWN])
def test_a_read_that_cannot_be_made_is_not_measured_never_healthy(
    answer: ModelKubeletRead,
) -> None:
    rig = _Rig({"node-a": _DIAL, "node-b": _DIAL})
    rig.run()
    rig.reader.reads.update({"node-a": answer, "node-b": answer})
    result = rig.run()
    assert result.outcome is EnumNodeUnreachableOutcome.INDETERMINATE
    assert result.alarms == ()
    assert "not measured" in result.evidence
    assert "node-a" in result.evidence
    # The open episodes are neither cleared nor raised again.
    rig.reader.reads.update({"node-a": _DIAL, "node-b": _DIAL})
    rig.run()
    assert len(rig.channel.posts) == 2


def test_an_unreachable_node_alarms_although_another_read_was_refused() -> None:
    result = _Rig({"node-a": _FORBIDDEN, "node-b": _BAD_GATEWAY}).run()
    assert result.outcome is EnumNodeUnreachableOutcome.ALARM
    assert [line.partition(": ")[0] for line in result.alarms] == ["node-b"]
    assert "not measured" in result.evidence


@pytest.mark.parametrize(
    "nodes",
    [None, "", "not json", '{"kind": "Status"}', _nodes(node_a="False")],
)
def test_an_unread_node_list_or_no_ready_node_is_never_ok(nodes: str | None) -> None:
    result = _Rig({}, nodes=nodes).run()
    assert result.outcome is EnumNodeUnreachableOutcome.INDETERMINATE


def test_a_probe_delivers_nothing() -> None:
    rig = _Rig({"node-a": _DIAL, "node-b": _OK})
    assert rig.run(write=False).outcome is EnumNodeUnreachableOutcome.ALARM
    assert rig.channel.posts == []


def test_the_contract_routes_and_schedules_the_condition() -> None:
    contract = yaml.safe_load(
        (_SRC / "node_lab_alarm/contract.yaml").read_text(encoding="utf-8")
    )
    topics = load_topics()
    for role in (
        "node_unreachable_run_started",
        "node_unreachable_run_completed",
        "node_unreachable_run_failed",
    ):
        assert topics[role] in contract["externally_consumed_topics"]
    assert "node_unreachable_requested" in contract["topics"]
    rows = [r for r in contract["alarm_sources"] if r["condition"] == CONDITION]
    assert [(r["severity"], r["posts_via"]) for r in rows] == [("page", "router")]
    assert "node-unreachable" in SCHEDULABLE_VERBS
    result = _Rig({"node-a": _OK, "node-b": _OK}).run()
    assert [t for t, _ in events_for(result, topics)] == [
        topics["node_unreachable_run_started"],
        topics["node_unreachable_run_completed"],
    ]


def test_the_verb_prints_the_reading_and_exits_by_outcome() -> None:
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load(
            (_SRC / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
        )
    )
    lines: list[str] = []
    code = run_node_unreachable(
        "node-unreachable",
        overlay=overlay,
        handler=_Rig({"node-a": _OK, "node-b": _BAD_GATEWAY}).handler,
        out=lines.append,
    )
    assert code == 2
    assert any(line.startswith("ALARM node-b: ") for line in lines)


def test_the_real_reader_reads_the_kubelet_health_path_through_the_prefix(
    tmp_path: Path,
) -> None:
    fake = tmp_path / "kubectl"
    fake.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    reader = KubectlNodeKubeletReader()
    read = reader.read_kubelet_health((str(fake),), "node-a", 30)
    assert read.stdout.strip() == "get --raw /api/v1/nodes/node-a/proxy/healthz"
    assert reader.read_nodes((str(fake),), 30).strip() == "get nodes -o json"
    with pytest.raises(NodeKubeletUnreadableError):
        reader.read_nodes((str(tmp_path / "absent"),), 30)
