# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime workload outside the apply and the exceptions follows the roll (OMN-27589)."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelRoll
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    DeclaredApplier,
    ImageTagReader,
    LabRolloutCommandError,
    LabRolloutContext,
    ModelCommandResult,
    WorkloadReader,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelLabRolloutSettings,
    ModelRolloutCheck,
    ModelRolloutStatusRow,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabRolloutPorts,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    StoreSettingsReader,
)

pytestmark = pytest.mark.unit

OLD = "20261219T120026Z-bb9de33a"
MIDDLE = "20261219T190000Z-0a1b2c3d"
NEW = "20261220T080300Z-f1b6e3d3"
LATEST = "20261220T100000Z-9e8d7c6b"
NOW = datetime(2026, 12, 20, 11, 0, tzinfo=UTC)
RUNTIME = "registry.example.invalid/team/omninode-runtime"
IMAGES = {
    "image_runtime": RUNTIME,
    "image_api": "registry.example.invalid/team/onex-api",
    "image_infra_migrate": "registry.example.invalid/team/infra-migrate",
    "image_cloud_migrate": "registry.example.invalid/team/cloud-migrate",
}
_KUBECONFIG = base64.b64encode(b"kubeconfig-placeholder").decode()


def _store() -> dict[str, str]:
    keys = load_lab_rollout_keys()
    values = {
        "registry_url": "http://push.example.invalid",
        "registry_repository": "team/omninode-runtime",
        "read_kubeconfig": _KUBECONFIG,
        "deploy_kubeconfig": _KUBECONFIG,
        "apply_command": "apply-lab-lane",
        "check_command": "lab-check",
        "status_command": "lab-status",
        "namespace": "lab-dev",
        **IMAGES,
    }
    return {keys[name]: value for name, value in values.items()}


def _spec(cronjob: bool, image: str) -> dict[str, Any]:
    template = {"spec": {"containers": [{"name": "runtime", "image": image}]}}
    if cronjob:
        return {"jobTemplate": {"spec": {"template": template}}}
    return {"replicas": 1, "template": template}


@dataclass
class FakeNamespace:
    """The fixture namespace: one declared Deployment, a member in neither list and a declared exception."""

    tags: dict[str, str] = field(
        default_factory=lambda: {
            "omninode-runtime": OLD,
            "member-x": OLD,
            "kept-y": OLD,
        }
    )
    exceptions: dict[str, str] = field(
        default_factory=lambda: {"kept-y": "branch build under test"}
    )
    calls: list[tuple[str, ...]] = field(default_factory=list)
    refuse_apply: bool = False
    cronjobs: frozenset[str] = frozenset()

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        self.calls.append(argv)
        exe = argv[0]
        if exe == "curl":
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"tags": [OLD, MIDDLE, NEW, LATEST]})
            )
        if exe == "kubectl" and "configmap" in argv:
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"data": self.exceptions})
            )
        if exe == "kubectl" and "get" in argv:
            items: list[dict[str, Any]] = [
                {
                    "kind": "CronJob" if name in self.cronjobs else "Deployment",
                    "metadata": {"name": name},
                    "spec": _spec(name in self.cronjobs, f"{RUNTIME}:{tag}"),
                    "status": {"readyReplicas": 1},
                }
                for name, tag in self.tags.items()
            ]
            return ModelCommandResult(returncode=0, stdout=json.dumps({"items": items}))
        if exe == "kubectl" and "set" in argv and "image" in argv:
            name = argv[argv.index("image") + 1].split("/", 1)[1]
            _, _, ref = argv[-1].partition("=")
            self.tags[name] = ref.rpartition(":")[2]
            return ModelCommandResult(returncode=0)
        if exe == "apply-lab-lane" and self.refuse_apply:
            return ModelCommandResult(returncode=1, stderr="FATAL: refused")
        if exe == "apply-lab-lane":
            # the declared apply moves only the Deployment the overlay declares
            flags = dict(zip(argv[1::2], argv[2::2], strict=False))
            self.tags["omninode-runtime"] = flags["--runtime-image"].rpartition(":")[2]
            return ModelCommandResult(returncode=0)
        return ModelCommandResult(returncode=0)

    def set_image_calls(self) -> list[tuple[str, ...]]:
        return [a for a in self.calls if a[0] == "kubectl" and "set" in a]


class _PassingCheck:
    def check(self, namespace: str) -> ModelRolloutCheck:
        return ModelRolloutCheck(signin_ok=True, answer_ok=True)


@dataclass
class _Rows:
    rows: list[ModelRolloutStatusRow]

    def write(self, row: ModelRolloutStatusRow) -> None:
        self.rows.append(row)


def _applier(lab: FakeNamespace) -> DeclaredApplier:
    ctx = LabRolloutContext(StoreSettingsReader(_store()), load_lab_rollout_keys(), lab)
    return DeclaredApplier(ctx, ImageTagReader(ctx), WorkloadReader(ctx))


ROLL = ModelRoll(namespace="lab-dev", from_tag=OLD, to_tag=NEW)


def test_undeclared_member_follows_roll() -> None:
    lab = FakeNamespace()
    _applier(lab).apply(ROLL)
    assert lab.tags["omninode-runtime"] == NEW
    assert lab.tags["member-x"] == NEW
    (call,) = lab.set_image_calls()
    assert "deployment/member-x" in call
    assert call[-1] == f"runtime={RUNTIME}:{NEW}"
    assert not any(part.startswith("--") and "env" in part for part in call)


def test_undeclared_member_follows_roll_and_goes_back_on_rollback() -> None:
    lab = FakeNamespace()
    applier = _applier(lab)
    applier.apply(ROLL)
    applier.roll_back(ROLL)
    assert lab.tags["member-x"] == OLD
    assert lab.tags["omninode-runtime"] == OLD
    assert lab.set_image_calls()[-1][-1] == f"runtime={RUNTIME}:{OLD}"


def test_undeclared_member_follows_roll_when_it_is_a_cronjob() -> None:
    lab = FakeNamespace(cronjobs=frozenset({"member-x"}))
    applier = _applier(lab)
    applier.apply(ROLL)
    assert lab.tags["member-x"] == NEW
    assert "cronjob/member-x" in lab.set_image_calls()[-1]
    applier.roll_back(ROLL)
    assert lab.tags["member-x"] == OLD


def test_declared_exception_is_untouched_by_the_roll_and_the_rollback() -> None:
    lab = FakeNamespace()
    applier = _applier(lab)
    applier.apply(ROLL)
    applier.roll_back(ROLL)
    assert lab.tags["kept-y"] == OLD
    assert all("deployment/kept-y" not in c for c in lab.set_image_calls())


def test_undeclared_member_follows_roll_left_on_an_older_build_rollback_keeps_the_lane() -> (
    None
):
    """The live shape: the lane runs a newer build than the member the last rolls left behind.

    A rollback returns the lane to the lane's own before-tag and the member to the member's, never the lane to the
    member's older build.
    """
    lab = FakeNamespace(
        tags={"omninode-runtime": MIDDLE, "member-x": OLD, "kept-y": OLD}
    )
    applier = _applier(lab)
    applier.apply(ModelRoll(namespace="lab-dev", from_tag=OLD, to_tag=NEW))
    assert lab.tags == {"omninode-runtime": NEW, "member-x": NEW, "kept-y": OLD}
    applier.roll_back(ModelRoll(namespace="lab-dev", from_tag=OLD, to_tag=NEW))
    assert lab.tags == {"omninode-runtime": MIDDLE, "member-x": OLD, "kept-y": OLD}


def test_undeclared_member_follows_roll_when_the_lane_already_runs_it() -> None:
    """No newer build: only the member is behind, so only it moves, and a rollback moves only it back."""
    lab = FakeNamespace(tags={"omninode-runtime": NEW, "member-x": OLD, "kept-y": OLD})
    applier = _applier(lab)
    applier.apply(ModelRoll(namespace="lab-dev", from_tag=OLD, to_tag=NEW))
    assert lab.tags["member-x"] == NEW
    applier.roll_back(ModelRoll(namespace="lab-dev", from_tag=OLD, to_tag=NEW))
    assert lab.tags == {"omninode-runtime": NEW, "member-x": OLD, "kept-y": OLD}


def test_a_refused_apply_does_not_restore_an_earlier_rolls_followers() -> None:
    lab = FakeNamespace()
    applier = _applier(lab)
    applier.apply(ROLL)
    lab.refuse_apply = True
    lab.calls.clear()
    with pytest.raises(LabRolloutCommandError):
        applier.apply(ModelRoll(namespace="lab-dev", from_tag=NEW, to_tag=LATEST))
    lab.refuse_apply = False
    applier.roll_back(ModelRoll(namespace="lab-dev", from_tag=NEW, to_tag=LATEST))
    assert lab.set_image_calls() == []
    assert lab.tags["member-x"] == NEW


def test_undeclared_member_follows_roll_so_the_run_completes() -> None:
    """Through the handler: the run rolls and completes, where it ended FAILED and held."""
    lab = FakeNamespace(tags={"omninode-runtime": NEW, "member-x": OLD, "kept-y": OLD})
    ctx = LabRolloutContext(StoreSettingsReader(_store()), load_lab_rollout_keys(), lab)
    workloads = WorkloadReader(ctx)
    tags = ImageTagReader(ctx)
    rows: list[ModelRolloutStatusRow] = []
    ports = LabRolloutPorts(
        registry=tags,
        workloads=workloads,
        applier=DeclaredApplier(ctx, tags, workloads),
        check=_PassingCheck(),
        status=_Rows(rows),
    )
    handler = HandlerLabRolloutScheduled(
        settings=ModelLabRolloutSettings(
            job_id="lab_rollout",
            run_interval_seconds=600,
            grace_seconds=120,
            namespace="lab-dev",
        ),
        ports=ports,
        clock=lambda: NOW,
    )
    event = handler.handle(
        ModelRuntimeTick(
            now=NOW,
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=NOW,
            correlation_id=uuid4(),
            scheduler_id="test",
            tick_interval_ms=1000,
        )
    )
    assert event is not None
    assert event.outcome == "completed", event.detail
    assert lab.tags["omninode-runtime"] == LATEST
    assert [row.verdict for row in rows] == [EnumRolloutVerdict.ROLLED]
    assert lab.tags["member-x"] == LATEST
