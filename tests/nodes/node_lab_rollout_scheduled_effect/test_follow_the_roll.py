# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime workload outside the apply and the exceptions follows the roll (OMN-27589)."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelRoll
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
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    StoreSettingsReader,
)

pytestmark = pytest.mark.unit

OLD = "20261219T120026Z-bb9de33a"
NEW = "20261220T080300Z-f1b6e3d3"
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

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        self.calls.append(argv)
        exe = argv[0]
        if exe == "curl":
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"tags": [OLD, NEW]})
            )
        if exe == "kubectl" and "configmap" in argv:
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"data": self.exceptions})
            )
        if exe == "kubectl" and "get" in argv:
            items: list[dict[str, Any]] = [
                {
                    "kind": "Deployment",
                    "metadata": {"name": name},
                    "spec": {
                        "replicas": 1,
                        "template": {
                            "spec": {
                                "containers": [
                                    {"name": "runtime", "image": f"{RUNTIME}:{tag}"}
                                ]
                            }
                        },
                    },
                }
                for name, tag in self.tags.items()
            ]
            return ModelCommandResult(returncode=0, stdout=json.dumps({"items": items}))
        if exe == "kubectl" and "set" in argv and "image" in argv:
            name = argv[argv.index("image") + 1].split("/", 1)[1]
            _, _, ref = argv[-1].partition("=")
            self.tags[name] = ref.rpartition(":")[2]
            return ModelCommandResult(returncode=0)
        if exe == "apply-lab-lane":
            # the declared apply moves only the Deployment the overlay declares
            flags = dict(zip(argv[1::2], argv[2::2], strict=False))
            self.tags["omninode-runtime"] = flags["--runtime-image"].rpartition(":")[2]
            return ModelCommandResult(returncode=0)
        return ModelCommandResult(returncode=0)

    def set_image_calls(self) -> list[tuple[str, ...]]:
        return [a for a in self.calls if a[0] == "kubectl" and "set" in a]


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


def test_declared_exception_is_untouched_by_the_roll_and_the_rollback() -> None:
    lab = FakeNamespace()
    applier = _applier(lab)
    applier.apply(ROLL)
    applier.roll_back(ROLL)
    assert lab.tags["kept-y"] == OLD
    assert all("deployment/kept-y" not in c for c in lab.set_image_calls())
