# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second namespace follows the newest build the first one ran successfully (OMN-28156).

The tags are the ones the lab registry listed on 2026-12-21: the build of 21:30 passed the check in the first
namespace, the build of 20:50 was applied and rolled back, and the followed namespace had run one build for five days.
"""

from __future__ import annotations

import base64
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
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    roll_lock,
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


def _hand_applied(
    tmp_path: Path,
    *,
    running: str,
    asked: str = PROVEN,
    answer_ok: bool = True,
    signin_ok: bool = True,
    ready: int = 1,
    sidecar: str | None = None,
    marked: bool = True,
    held: str | None = None,
    held_namespace: str = "ns-under-test",
    moves_to: str | None = None,
    lock_held: bool = False,
    argv: tuple[str, ...] | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> tuple[int, FileProvenBuild]:
    """``--record-running`` through the host run, with the registry, the cluster and the check as commands on PATH."""
    keys = load_lab_rollout_keys()
    state = tmp_path / "state"
    state.mkdir()
    if marked:
        (state / runtime_lab_rollout_tick.SCHEDULED_MARK_FILE).write_text("{}")
    port = FileProvenBuild(state / runtime_lab_rollout_tick.PROVEN_BUILD_FILE)
    if held is not None:
        port.write(ModelProvenBuild(namespace=held_namespace, tag=held, proven_at=NOW))

    def listed(running_tag: str) -> dict[str, Any]:
        deployments = [
            (
                "omninode-runtime",
                [{"name": "rt", "image": f"r.example/rt:{running_tag}"}],
            )
        ]
        if sidecar is not None:
            deployments.append(
                ("sign-in", [{"name": "seed", "image": f"r.example/rt:{sidecar}"}])
            )
        return {
            "items": [
                {
                    "kind": "Deployment",
                    "metadata": {"name": name},
                    "spec": {
                        "replicas": 1,
                        "template": {"spec": {"containers": held_}},
                    },
                    "status": {"readyReplicas": ready},
                }
                for name, held_ in deployments
            ]
        }

    (tmp_path / "workloads.json").write_text(json.dumps(listed(running)))
    if moves_to is not None:
        (tmp_path / "workloads-after.json").write_text(json.dumps(listed(moves_to)))
    answer = {"signin_ok": signin_ok, "answer_ok": answer_ok, "detail": ""}
    move = (
        f"cp {tmp_path / 'workloads-after.json'} {tmp_path / 'workloads.json'}; "
        if moves_to is not None
        else ""
    )
    scripts = {
        "curl": f"echo '{json.dumps({'tags': TAGS})}'",
        "kubectl": f'case "$*" in *configmap*) ;; *) cat {tmp_path}/workloads.json ;; esac',
        "lab-check": f"{move}echo '{json.dumps(answer)}'",
    }
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in scripts.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    kubeconfig = base64.b64encode(b"test").decode()
    images = (
        "image_runtime",
        "image_api",
        "image_infra_migrate",
        "image_cloud_migrate",
    )
    environ = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        keys["namespace"]: "ns-under-test",
        keys["registry_url"]: "http://registry.example",
        keys["registry_repository"]: "lab/runtime",
        keys["read_kubeconfig"]: kubeconfig,
        keys["deploy_kubeconfig"]: kubeconfig,
        keys["check_command"]: "lab-check",
        **{keys[logical]: f"r.example/{logical}" for logical in images},
        keys["image_runtime"]: "r.example/rt",
    }
    if argv is not None:
        assert monkeypatch is not None
        rolled: list[int] = []

        def no_roll(**_: object) -> int:
            rolled.append(1)
            return 0

        monkeypatch.setattr(
            runtime_lab_rollout_tick, "host_store_environment", lambda: environ
        )
        monkeypatch.setattr(runtime_lab_rollout_tick, "run_once", no_roll)
        code = runtime_lab_rollout_tick.main(
            ["--state-dir", str(state), "--command-timeout-seconds", "30", *argv]
        )
        assert rolled == []
    elif lock_held:
        with roll_lock(state / runtime_lab_rollout_tick.ROLL_LOCK_FILE, 0):
            code = runtime_lab_rollout_tick.record_running(
                asked,
                environ=environ,
                now=NOW,
                state_dir=state,
                command_timeout_s=30,
            )
    else:
        code = runtime_lab_rollout_tick.record_running(
            asked,
            environ=environ,
            now=NOW,
            state_dir=state,
            command_timeout_s=30,
        )
    return code, port


def test_a_hand_applied_build_that_passes_the_check_records_its_tag(
    tmp_path: Path,
) -> None:
    code, port = _hand_applied(tmp_path, running=PROVEN, held=BEFORE)
    assert code == runtime_lab_rollout_tick.EXIT_COMPLETED
    recorded = port.read()
    assert recorded is not None
    assert (recorded.tag, recorded.namespace) == (PROVEN, "ns-under-test")


@pytest.mark.parametrize(
    "case",
    [
        {"answer_ok": False},
        {"running": BEFORE},
        {"sidecar": BEFORE},
        {"ready": 0},
        {
            "running": "20261221T213002Z-2f4bbce5-mkt-0000000000",
            "asked": "20261221T213002Z-2f4bbce5-mkt-0000000000",
        },
        {"running": "20261221T235900Z-00000000", "asked": "20261221T235900Z-00000000"},
        {"marked": False},
        {"signin_ok": False},
        {"moves_to": BEFORE},
        {"held_namespace": "another-ns"},
        {"lock_held": True},
    ],
    ids=[
        "check-failed",
        "other-build-running",
        "one-container-behind",
        "not-ready",
        "not-a-build-tag",
        "not-in-registry",
        "unmarked-state-dir",
        "signin-failed",
        "build-moved-during-check",
        "record-of-another-namespace",
        "roll-lock-held",
    ],
)
def test_a_refused_hand_record_records_nothing_new(
    tmp_path: Path, case: dict[str, Any]
) -> None:
    code, port = _hand_applied(tmp_path, held=OLD, **{"running": PROVEN, **case})
    assert code == runtime_lab_rollout_tick.EXIT_FAILED
    recorded = port.read()
    assert recorded is not None
    assert recorded.tag == OLD
    assert recorded.namespace == case.get("held_namespace", "ns-under-test")


def test_the_command_line_records_the_named_build_and_never_rolls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, port = _hand_applied(
        tmp_path,
        running=PROVEN,
        held=BEFORE,
        argv=("--record-running", PROVEN),
        monkeypatch=monkeypatch,
    )
    assert code == runtime_lab_rollout_tick.EXIT_COMPLETED
    recorded = port.read()
    assert recorded is not None
    assert recorded.tag == PROVEN


@pytest.mark.parametrize(
    "argv",
    [("--record-running", ""), ("--record-running=",)],
    ids=["separate-empty-value", "equals-form"],
)
def test_an_empty_record_running_value_records_nothing_and_never_rolls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    code, port = _hand_applied(
        tmp_path,
        running=PROVEN,
        held=OLD,
        argv=argv,
        monkeypatch=monkeypatch,
    )
    assert code == runtime_lab_rollout_tick.EXIT_FAILED
    recorded = port.read()
    assert recorded is not None
    assert recorded.tag == OLD
