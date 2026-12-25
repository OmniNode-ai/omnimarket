# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26823: the start step asks the brief node and has the brief written before the launch unit runs.

Golden chain from the start envelope on the ingress topic to the launch unit that carries the written
file, over a bus wired from the three contracts alone: the orchestrator, the brief node and the brief
writer. Exemplar: node_lane_work_event_classify_compute's golden chain and the worker brief node's own
golden chain test. Error chains remove one hop from a contract and see the chain stall before the launch.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.lane_work import ModelLaneWorkEvent

from omnimarket.nodes.node_lane_work_orchestrator.event_topics import (
    ROLE_BRIEF_REQUEST,
    ROLE_BRIEF_WRITE,
    ROLE_INGRESS,
    topic_for,
)
from omnimarket.nodes.node_lane_work_orchestrator.models.model_lane_work_ingress import (
    ModelLaneWorkIngress,
)

from .rig_brief_chain import (
    BRIEF_NODE,
    ORCHESTRATOR,
    WRITE_NODE,
    ContractBus,
    copy_contracts,
)
from .rig_lane_work import CHANGE, HEAD, make_orchestrator, worker_ready_overlay

pytestmark = pytest.mark.unit

BRIEF_BUILT = "onex.evt.omnimarket.lane-work-worker-brief-built.v1"
BRIEF_WRITTEN = "onex.evt.omnimarket.lane-work-worker-brief-written.v1"


def _start_envelope() -> ModelLaneWorkIngress:
    return ModelLaneWorkIngress(
        correlation_id=uuid4(),
        event=ModelLaneWorkEvent(
            kind="start",
            input_id="start-1",
            change=CHANGE,
            head_sha=HEAD,
            worker_tier="claude-medium",
            red_kind="log_read",
            evidence=("FAILED tests/unit/test_x.py::test_y - AssertionError",),
        ),
    )


def _chain(tmp_path: Path, contracts_root: Path | None = None) -> ContractBus:
    briefs = tmp_path / "briefs"
    orchestrator = make_orchestrator(
        overlay=worker_ready_overlay(brief_path=str(briefs))
    )
    kwargs: dict[str, Any] = {"probe": lambda: sorted(p.name for p in briefs.glob("*"))}
    if contracts_root is not None:
        kwargs["contracts_root"] = contracts_root
    return ContractBus(orchestrator, **kwargs)


def _run_start(bus: ContractBus) -> None:
    bus.publish(
        "caller", topic_for(ROLE_INGRESS), _start_envelope().model_dump(mode="json")
    )
    bus.run()


def _argv_value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_golden_chain_from_the_start_envelope_to_the_launch_unit_carrying_the_file(
    tmp_path: Path,
) -> None:
    bus = _chain(tmp_path)
    _run_start(bus)

    # One declared topic hop each way, in order, one message each.
    order = [d.topic for d in bus.published if d.source != "caller"]
    wanted = [
        topic_for(ROLE_BRIEF_REQUEST),
        BRIEF_BUILT,
        topic_for(ROLE_BRIEF_WRITE),
        BRIEF_WRITTEN,
    ]
    hops = [topic for topic in order if topic in wanted]
    assert hops == wanted
    units = bus.launch_units()
    assert len(units) == 1

    built = bus.on(BRIEF_BUILT)[0].payload
    written = bus.on(BRIEF_WRITTEN)[0].payload
    unit = units[0].payload

    # The brief is the red's: its verdict, evidence and head, from the start envelope.
    assert HEAD in built["brief_text"]
    assert "log_read" in built["brief_text"]
    assert "AssertionError" in built["brief_text"]
    assert built["brief_file_name"].endswith(".worker-brief.md")

    # The launch unit carries the written file: the argv names it, it holds the brief, and it was
    # on disk at the moment the launch unit was published.
    path = Path(_argv_value(unit["argv"], "--brief"))
    assert path == tmp_path / "briefs" / built["brief_file_name"]
    assert path.read_text() == built["brief_text"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == built["brief_sha256"]
    assert written["brief_path"] == str(path)
    assert units[0].probe == [built["brief_file_name"]]
    # No file was on disk when the brief was only asked for.
    assert bus.on(topic_for(ROLE_BRIEF_REQUEST))[0].probe == []
    assert bus.orchestrator.workflow_for_action(unit["work_unit_id"]) is not None
    workflow = bus.orchestrator.workflow_for_change(
        CHANGE.owner, CHANGE.repo, CHANGE.pr_number
    )
    assert workflow is not None
    assert bus.orchestrator.state_of(workflow).name == "awaiting_worker"


def test_every_hop_is_declared_in_the_contracts() -> None:
    import yaml

    from .rig_brief_chain import NODES

    contracts = {
        node: yaml.safe_load((NODES / node / "contract.yaml").read_text())
        for node in (ORCHESTRATOR, BRIEF_NODE, WRITE_NODE)
    }
    orch = contracts[ORCHESTRATOR]["event_bus"]
    for topic in (topic_for(ROLE_BRIEF_REQUEST), topic_for(ROLE_BRIEF_WRITE)):
        assert topic in orch["publish_topics"]
    for topic in (BRIEF_BUILT, BRIEF_WRITTEN):
        assert topic in orch["subscribe_topics"]
    assert (
        topic_for(ROLE_BRIEF_REQUEST)
        in contracts[BRIEF_NODE]["event_bus"]["subscribe_topics"]
    )
    assert BRIEF_BUILT in contracts[BRIEF_NODE]["event_bus"]["publish_topics"]
    assert (
        topic_for(ROLE_BRIEF_WRITE)
        in contracts[WRITE_NODE]["event_bus"]["subscribe_topics"]
    )
    assert BRIEF_WRITTEN in contracts[WRITE_NODE]["event_bus"]["publish_topics"]
    # Each topic the orchestrator reads or writes for the hops has its broker grant.
    grants = {
        (g["name"], g["operation"])
        for entry in contracts[ORCHESTRATOR]["broker_acl_grants"]
        for g in entry["grants"]
    }
    for topic in (BRIEF_BUILT, BRIEF_WRITTEN):
        assert (topic, "READ") in grants
    for topic in (topic_for(ROLE_BRIEF_REQUEST), topic_for(ROLE_BRIEF_WRITE)):
        assert (topic, "WRITE") in grants


def _drop_write_subscription(node: str, contract: dict[str, Any]) -> None:
    if node == WRITE_NODE:
        contract["event_bus"]["subscribe_topics"] = []


def _drop_written_intake(node: str, contract: dict[str, Any]) -> None:
    if node == ORCHESTRATOR:
        contract["event_bus"]["subscribe_topics"] = [
            t for t in contract["event_bus"]["subscribe_topics"] if t != BRIEF_WRITTEN
        ]


def _drop_built_intake(node: str, contract: dict[str, Any]) -> None:
    if node == ORCHESTRATOR:
        contract["event_bus"]["subscribe_topics"] = [
            t for t in contract["event_bus"]["subscribe_topics"] if t != BRIEF_BUILT
        ]


@pytest.mark.parametrize(
    "edit",
    [_drop_write_subscription, _drop_written_intake, _drop_built_intake],
    ids=["writer-not-subscribed", "written-not-read", "built-not-read"],
)
def test_with_a_hop_removed_from_the_contract_no_launch_unit_runs(
    tmp_path: Path, edit: Any
) -> None:
    root = copy_contracts(tmp_path / "contracts", edit)
    bus = _chain(tmp_path, root)
    _run_start(bus)
    assert bus.launch_units() == []
    # Positive control: the same chain with the contracts untouched reaches the launch.
    control = _chain(tmp_path / "control", copy_contracts(tmp_path / "same"))
    _run_start(control)
    assert len(control.launch_units()) == 1


def test_a_write_that_fails_publishes_no_launch_unit(tmp_path: Path) -> None:
    blocker = tmp_path / "briefs"
    blocker.write_text("a file where the directory should be")
    bus = _chain(tmp_path)
    with pytest.raises(OSError, match=r"exists|directory"):
        _run_start(bus)
    assert bus.launch_units() == []
