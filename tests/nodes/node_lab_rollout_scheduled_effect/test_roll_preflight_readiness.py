# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A roll is not applied onto a namespace that already has a Deployment that is not Ready (OMN-27589, AC4).

The declared apply command waits on every Deployment and exits 1 when one never becomes Ready; the handler then sent
that apply failure to the rollback, whose apply is the same command with the old tag. Every workload restarted each
tick and the newest build never arrived. The readiness is read before the apply: nothing is applied, nothing is rolled
back, and one STATUS row names the Deployment.
"""

from __future__ import annotations

import pytest

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelWorkloadImage
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelDeploymentReadiness,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    T0,
    FakeWorkloads,
    Rig,
    make_ports,
    tick,
)

pytestmark = pytest.mark.unit

NEWER = "20261219T121025Z-f98a6b54"
OLDER = "20261214T1906Z-0f0f0f0f"


def _ready(name: str) -> ModelDeploymentReadiness:
    return ModelDeploymentReadiness(
        name=name,
        ready_replicas=1,
        desired_replicas=1,
        available=True,
        progressing=True,
        reason="NewReplicaSetAvailable",
    )


def _rig(readiness: tuple[ModelDeploymentReadiness, ...]) -> Rig:
    rig = make_ports(
        tags=(NEWER, OLDER),
        images=(ModelWorkloadImage(image="runtime", tag=OLDER),),
    )
    workloads = rig.ports.workloads
    assert isinstance(workloads, FakeWorkloads)
    workloads.readiness = readiness
    return rig


def test_an_unready_deployment_blocks_the_apply_and_the_rollback() -> None:
    rig = _rig(
        (
            _ready("onex-api"),
            ModelDeploymentReadiness(
                name="qdrant",
                ready_replicas=0,
                desired_replicas=1,
                available=False,
                progressing=True,
                reason="MinimumReplicasUnavailable",
            ),
        )
    )
    event = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(
        tick(T0)
    )
    assert event is not None
    assert event.outcome == "failed"
    assert rig.applier.applied == []
    assert rig.applier.rolled_back == []
    assert len(rig.status.rows) == 1
    row = rig.status.rows[0]
    assert row.verdict == EnumRolloutVerdict.FAILED
    assert row.detail == (
        f"the roll to {NEWER} was not applied: Deployment qdrant is not Ready"
        " (MinimumReplicasUnavailable); nothing was changed"
    )
    assert "qdrant" in event.detail


def test_fewer_ready_replicas_than_desired_is_not_ready_without_conditions() -> None:
    rig = _rig(
        (
            ModelDeploymentReadiness(
                name="onex-worker",
                ready_replicas=1,
                desired_replicas=2,
                available=None,
                progressing=None,
                reason="1/2 replicas ready",
            ),
        )
    )
    event = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(
        tick(T0)
    )
    assert event is not None
    assert event.outcome == "failed"
    assert rig.applier.applied == []
    assert "Deployment onex-worker is not Ready" in rig.status.rows[0].detail


def test_a_ready_namespace_still_rolls() -> None:
    rig = _rig((_ready("onex-api"), _ready("qdrant")))
    event = HandlerLabRolloutScheduled(ports=rig.ports, settings=SETTINGS).handle(
        tick(T0)
    )
    assert event is not None
    assert event.outcome == "completed"
    assert len(rig.applier.applied) == 1
    assert rig.applier.rolled_back == []
    assert rig.status.rows[0].verdict == EnumRolloutVerdict.ROLLED
