# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An apply refused before its first change is not rolled back (OMN-28116).

The handler runs over the real declared applier; only the command runner is a double.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    DeclaredApplier,
    ImageTagReader,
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

OLD = "20261228T120026Z-bb9de33a"
NEW = "20261228T190000Z-0a1b2c3d"
NOW = datetime(2026, 12, 28, 22, 0, tzinfo=UTC)
RUNTIME = "registry.example.invalid/team/omninode-runtime"
IMAGES = {
    "image_runtime": RUNTIME,
    "image_api": "registry.example.invalid/team/onex-api",
    "image_infra_migrate": "registry.example.invalid/team/infra-migrate",
    "image_cloud_migrate": "registry.example.invalid/team/cloud-migrate",
}

# The words the overlay's persistence reading prints (exit 3), before the first change and after the last.
READER_REFUSED = "error: the reader answered HTTP 503 BEFORE the rebuild; there is no baseline to compare against"
PLAN_REFUSED = (
    "error: /v1/tenant/plan answered HTTP 503 with no tenant row BEFORE the rebuild; "
    "there is no baseline to compare against"
)


@dataclass
class FakeLab:
    """One runtime Deployment and an apply command that answers as scripted on its first call."""

    returncode: int
    stderr: str
    tag: str = OLD
    applies: int = 0
    rows: list[ModelRolloutStatusRow] = field(default_factory=list)

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        if argv[0] == "curl":
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"tags": [OLD, NEW]})
            )
        if argv[0] == "kubectl" and "configmap" in argv:
            return ModelCommandResult(returncode=0, stdout=json.dumps({"data": {}}))
        if argv[0] == "kubectl":
            container = {"name": "runtime", "image": f"{RUNTIME}:{self.tag}"}
            deployment = {
                "kind": "Deployment",
                "metadata": {"name": "omninode-runtime"},
                "spec": {
                    "replicas": 1,
                    "template": {"spec": {"containers": [container]}},
                },
                "status": {"readyReplicas": 1},
            }
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"items": [deployment]})
            )
        self.applies += 1
        if self.applies == 1:
            return ModelCommandResult(returncode=self.returncode, stderr=self.stderr)
        flags = dict(zip(argv[1::2], argv[2::2], strict=False))
        self.tag = flags["--runtime-image"].rpartition(":")[2]
        return ModelCommandResult(returncode=0)

    def check(self, namespace: str) -> ModelRolloutCheck:
        return ModelRolloutCheck(signin_ok=True, answer_ok=True)

    def write(self, row: ModelRolloutStatusRow) -> None:
        self.rows.append(row)


def _handler(lab: FakeLab) -> HandlerLabRolloutScheduled:
    keys = load_lab_rollout_keys()
    kubeconfig = base64.b64encode(b"kubeconfig-placeholder").decode()
    values = {
        "registry_url": "http://push.example.invalid",
        "registry_repository": "team/omninode-runtime",
        "read_kubeconfig": kubeconfig,
        "deploy_kubeconfig": kubeconfig,
        "apply_command": "apply-lab-lane",
        "namespace": "lab-dev",
        **IMAGES,
    }
    store = {keys[name]: value for name, value in values.items()}
    ctx = LabRolloutContext(StoreSettingsReader(store), keys, lab)
    tags = ImageTagReader(ctx)
    workloads = WorkloadReader(ctx)
    ports = LabRolloutPorts(
        registry=tags,
        workloads=workloads,
        applier=DeclaredApplier(ctx, tags, workloads),
        check=lab,
        status=lab,
    )
    settings = ModelLabRolloutSettings(
        job_id="lab_rollout",
        run_interval_seconds=600,
        grace_seconds=120,
        namespace="lab-dev",
    )
    return HandlerLabRolloutScheduled(settings=settings, ports=ports, clock=lambda: NOW)


def _tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


@pytest.mark.parametrize("refusal", [READER_REFUSED, PLAN_REFUSED])
def test_a_refusal_before_the_first_change_rolls_nothing_back(refusal: str) -> None:
    lab = FakeLab(
        returncode=3, stderr=f"NOTE: a line the script printed first\n{refusal}\n"
    )
    handler = _handler(lab)

    event = handler.handle(_tick(NOW))

    assert event is not None
    assert event.outcome == "failed"
    assert lab.applies == 1, "the roll back ran the apply again"
    assert [row.verdict for row in lab.rows] == [EnumRolloutVerdict.FAILED]
    assert "BEFORE the rebuild" in lab.rows[0].detail
    assert lab.rows[0].detail.endswith("; nothing was changed")

    # Nothing is held: the next due tick applies the same roll.
    again = handler.handle(_tick(NOW + timedelta(seconds=900)))
    assert again is not None
    assert again.outcome == "completed", again.detail
    assert lab.applies == 2
    assert lab.tag == NEW


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        pytest.param(1, "FATAL: a Deployment did not roll out", id="apply-failed"),
        pytest.param(
            3,
            "error: no running onex-api pod in lab-dev",
            id="reading-refused-after-the-change",
        ),
        pytest.param(
            1,
            "FAILED:   the reader lost a row. NOTE: the onex-api pod started BEFORE the current database",
            id="verdict-after-the-change",
        ),
        pytest.param(1, READER_REFUSED, id="the-words-without-the-exit-code"),
    ],
)
def test_a_refusal_after_the_first_change_still_rolls_back(
    returncode: int, stderr: str
) -> None:
    lab = FakeLab(returncode=returncode, stderr=stderr)

    event = _handler(lab).handle(_tick(NOW))

    assert event is not None
    assert event.outcome == "failed"
    assert lab.applies == 2, "the roll back did not run the apply"
    assert f"rolled back to {OLD}" in lab.rows[0].detail
