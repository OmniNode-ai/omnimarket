# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second namespace follows the newest build the first one ran successfully (OMN-28156).

The tags are the ones the lab registry listed on 2026-12-21: the build of 21:30 passed the check in the first
namespace, the build of 20:50 was applied and rolled back, and the followed namespace had run one build for five days.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelWorkloadImage
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_apply,
    runtime_lab_rollout_tick,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_proven_build import (
    FileProvenBuild,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelProvenBuild,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabRolloutPorts,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    FakeApplier,
    FakeCheck,
    FakeRegistry,
    FakeStatus,
    FakeWorkloads,
    tick,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 21, 21, 58, tzinfo=UTC)
OLD = "20261216T005118Z-1c069d77"
BEFORE = "20261221T193001Z-4f8a7cdf"
REFUSED = "20261221T205003Z-e31a7b01"
PROVEN = "20261221T213002Z-2f4bbce5"
UNPROVEN = "20261221T215001Z-d5b6cd25"
TAGS = (OLD, BEFORE, REFUSED, PROVEN, UNPROVEN)


def _run(
    *,
    running: str,
    tags: tuple[str, ...] = TAGS,
    check: FakeCheck | None = None,
    proven: FileProvenBuild | None = None,
    follows: FileProvenBuild | None = None,
) -> tuple[ModelScheduleRunEvent, FakeApplier, FakeStatus]:
    workloads = FakeWorkloads((ModelWorkloadImage(image="r.example/rt", tag=running),))
    applier, status = FakeApplier(workloads=workloads), FakeStatus()
    event = HandlerLabRolloutScheduled(
        settings=SETTINGS,
        ports=LabRolloutPorts(
            registry=FakeRegistry(tags),
            workloads=workloads,
            applier=applier,
            check=check or FakeCheck(),
            status=status,
            proven=proven,
            follows=follows,
        ),
        clock=lambda: NOW,
    ).handle(tick(NOW))
    assert event is not None
    return event, applier, status


def _record(path: Path, tag: str = PROVEN) -> FileProvenBuild:
    port = FileProvenBuild(path)
    port.write(ModelProvenBuild(namespace="first", tag=tag, proven_at=NOW))
    return port


def test_a_roll_whose_check_passed_records_its_tag(tmp_path: Path) -> None:
    port = FileProvenBuild(tmp_path / "state" / "proven-build.json")
    event, _, _ = _run(running=BEFORE, tags=(BEFORE, PROVEN), proven=port)
    assert event.outcome == "completed"
    recorded = port.read()
    assert recorded is not None
    assert (recorded.tag, recorded.namespace) == (PROVEN, SETTINGS.namespace)


def test_a_rolled_back_roll_records_nothing_new(tmp_path: Path) -> None:
    port = _record(tmp_path / "proven-build.json", BEFORE)
    event, _, status = _run(
        running=BEFORE,
        tags=(BEFORE, REFUSED),
        check=FakeCheck(answer_ok=False),
        proven=port,
    )
    assert event.outcome == "failed"
    assert status.rows[-1].verdict is EnumRolloutVerdict.ROLLED_BACK
    recorded = port.read()
    assert recorded is not None
    assert recorded.tag == BEFORE


def test_an_update_that_follows_rolls_to_the_proven_build_not_the_newest(
    tmp_path: Path,
) -> None:
    follows = _record(tmp_path / "proven-build.json")
    event, applier, status = _run(running=OLD, follows=follows)
    assert event.outcome == "completed"
    assert [(r.from_tag, r.to_tag) for r in applier.applied] == [(OLD, PROVEN)]
    assert status.rows[-1].verdict is EnumRolloutVerdict.ROLLED


def test_an_update_that_follows_is_done_once_it_runs_the_proven_build(
    tmp_path: Path,
) -> None:
    follows = _record(tmp_path / "proven-build.json")
    event, applier, _ = _run(running=PROVEN, follows=follows)
    assert event.outcome == "completed"
    assert applier.applied == []
    assert UNPROVEN not in event.detail


@pytest.mark.parametrize("content", [None, "not json", '{"tag": ""}'])
def test_an_update_that_follows_refuses_an_unreadable_record(
    tmp_path: Path, content: str | None
) -> None:
    path = tmp_path / "proven-build.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    event, applier, _ = _run(running=OLD, follows=FileProvenBuild(path))
    assert event.outcome == "failed"
    assert "no proven build is recorded" in event.detail
    assert applier.applied == []


def test_an_update_that_follows_refuses_a_build_the_registry_does_not_list(
    tmp_path: Path,
) -> None:
    follows = _record(tmp_path / "proven-build.json")
    event, applier, _ = _run(running=OLD, tags=(OLD, BEFORE, UNPROVEN), follows=follows)
    assert event.outcome == "failed"
    assert PROVEN in event.detail
    assert applier.applied == []


def test_the_host_run_follows_the_named_units_record(tmp_path: Path) -> None:
    """The unit names whose record it follows; a namespace followed from a record nobody wrote rolls nothing."""
    keys = load_lab_rollout_keys()
    state = tmp_path / "second"
    curl = tmp_path / "bin" / "curl"
    curl.parent.mkdir()
    curl.write_text(f"#!/bin/sh\necho '{json.dumps({'tags': TAGS})}'\n")
    curl.chmod(0o755)
    code = runtime_lab_rollout_tick.run_once(
        environ={
            "PATH": f"{curl.parent}:/usr/bin:/bin",
            keys["namespace"]: "ns-under-test",
            keys["registry_url"]: "http://registry.example",
            keys["registry_repository"]: "lab/runtime",
            runtime_lab_rollout_tick.FOLLOWS_ENV: "first",
        },
        now=NOW,
        state_dir=state,
        command_timeout_s=5,
    )
    assert code == runtime_lab_rollout_tick.EXIT_FAILED
    reading = json.loads((state / "last-run.json").read_text())
    assert "no proven build is recorded" in reading["detail"]


def test_the_second_unit_follows_the_first_units_state_directory() -> None:
    """The unit names the first unit's state directory, and shares no namespace, command or deploy login with it."""
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_host_installer_registry_units")
        .joinpath("contract.yaml")
        .read_text()
    )
    units = next(
        block for block in _mappings(contract) if {"lab-rollout"} <= set(block)
    )
    first, second = units["lab-rollout"], units["stability-rollout"]
    follows = second["environment"][runtime_lab_rollout_tick.FOLLOWS_ENV]
    assert Path(first["evidence_file"]).parent.name == follows
    assert Path(second["evidence_file"]).parent.name != follows
    assert (
        Path(second["evidence_file"]).parent.parent
        == Path(first["evidence_file"]).parent.parent
    )
    theirs, ours = (
        first["store_environment"]["names"],
        second["store_environment"]["names"],
    )
    keys = load_lab_rollout_keys()
    for logical in ("namespace", "apply_command", "check_command", "deploy_kubeconfig"):
        assert ours[keys[logical]] != theirs[keys[logical]]


def _mappings(node: object) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _mappings(value)


def _tier_of(tmp_path: Path, *extra: str) -> str:
    seen: list[tuple[str, ...]] = []

    def run(argv: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> int:
        seen.append(tuple(argv))
        return 0

    code = runtime_lab_rollout_apply.main(
        [
            "--overlay-clone",
            str(tmp_path),
            "--ref",
            "some-ref",
            "--script",
            "apply.sh",
            "--namespace",
            "ns",
            "--scratch-root",
            str(tmp_path),
            *extra,
            "--runtime-image",
            "r.example/rt:t",
        ],
        run=run,
    )
    assert code == 0
    script = seen[-1]
    assert script[-2:] == ("--runtime-image", "r.example/rt:t")
    return script[script.index("--tier") + 1]


def test_the_apply_command_passes_the_tier_it_is_given(tmp_path: Path) -> None:
    assert _tier_of(tmp_path) == "shared"
    assert _tier_of(tmp_path, "--tier", "second-tier") == "second-tier"
