# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CronJob pins older than the maximum age raise one alarm, and the apply carries the proven factory image (OMN-28116)."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import ModelProvenBuild

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
NEWER = "20261222T1900Z-bbbbbbbb"
PROVEN = "20261222T1800Z-aaaaaaaa"
STALE = "20261218T2025Z-1439b3c6"
STALE_HAND = "20261220T1915Z-28116-cbc9e010c-6a097da4"
FRESH = "20261222T0900Z-cccccccc"

REG = "registry.example.invalid"
RUNTIME = f"{REG}/lab/omninode-runtime"
FACTORY = f"{REG}/lab/omninode-factory"
IMAGES = {
    "image_runtime": RUNTIME,
    "image_api": f"{REG}/lab/api",
    "image_infra_migrate": f"{REG}/lab/infra-migrate",
    "image_cloud_migrate": f"{REG}/lab/cloud-migrate",
}
CRONJOBS: dict[str, dict[str, str]] = {
    "lab-mac-jobs": {"fill-tick": f"{FACTORY}:{STALE_HAND}"},
    "lab-landing": {"landing-tick": f"{RUNTIME}:{STALE}"},
    "lab-checks": {
        "reading-hourly": f"{FACTORY}:{FRESH}",
        "reconcile": "alpine/k8s:1.31.4",
    },
    "lab-factory": {"health": f"{FACTORY}:{STALE}"},
}


@dataclass
class Runner:
    factory_tags: tuple[str, ...] = (PROVEN,)
    can_patch: bool = True
    cronjobs: dict[str, dict[str, str]] = field(default_factory=lambda: CRONJOBS)
    running: str = PROVEN
    fail_first_apply: bool = False
    rows: list[dict[str, Any]] = field(default_factory=list)
    applies: list[tuple[str, ...]] = field(default_factory=list)

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        exe = argv[0]
        out = ""
        if exe == "curl" and "/manifests/" in argv[-1]:
            # The same layers under every tag: a build that brings no new schema steps (OMN-27589).
            body = {
                "config": {"digest": "sha256:c"},
                "layers": [{"digest": "sha256:l"}],
            }
            return ModelCommandResult(returncode=0, stdout=json.dumps(body))
        if exe == "curl" and "/blobs/" in argv[-1]:
            return ModelCommandResult(returncode=0, stdout='{"config": {}}')

        if exe == "curl":
            repository = argv[-1].split("/v2/", 1)[1].removesuffix("/tags/list")
            tags = (
                self.factory_tags if repository.endswith("factory") else (NEWER, PROVEN)
            )
            out = json.dumps({"tags": list(tags)})
        elif exe == "kubectl" and "can-i" in argv:
            if not self.can_patch:
                return ModelCommandResult(returncode=1, stdout="no\n")
            out = "yes\n"
        elif exe == "kubectl" and "configmap" in argv:
            out = ""
        elif exe == "kubectl" and "cronjobs" in argv:
            namespace = argv[argv.index("--namespace") + 1]
            out = json.dumps(
                {
                    "items": [
                        {
                            "metadata": {"name": name},
                            "spec": {
                                "jobTemplate": {
                                    "spec": {
                                        "template": {
                                            "spec": {"containers": [{"image": image}]}
                                        }
                                    }
                                }
                            },
                        }
                        for name, image in self.cronjobs.get(namespace, {}).items()
                    ]
                }
            )
        elif exe == "kubectl":
            out = json.dumps(
                {
                    "items": [
                        {
                            "metadata": {"name": "runtime"},
                            "spec": {
                                "template": {
                                    "spec": {
                                        "containers": [
                                            {"image": f"{image}:{self.running}"}
                                            for image in IMAGES.values()
                                        ]
                                    }
                                }
                            },
                            "status": {"readyReplicas": 1},
                        }
                    ]
                }
            )
        elif exe == "apply-lab-lane":
            self.applies.append(argv)
            if self.fail_first_apply and len(self.applies) == 1:
                return ModelCommandResult(returncode=1, stderr="FATAL: refused\n")
            self.running = NEWER
        elif exe == "lab-check":
            out = '{"signin_ok": true, "answer_ok": true}'
        elif exe == "lab-status":
            assert stdin is not None
            self.rows.append(json.loads(stdin))
        return ModelCommandResult(returncode=0, stdout=out)


class Reader:
    def __init__(self, store: dict[str, str]) -> None:
        self._store = store

    def read(self, key_name: str) -> str | None:
        return self._store.get(key_name)


class Proven:
    def __init__(self, tag: str | None) -> None:
        self._build = (
            ModelProvenBuild(namespace="fixture-namespace", tag=tag, proven_at=T0)
            if tag
            else None
        )

    def read(self) -> ModelProvenBuild | None:
        return self._build

    def write(self, build: ModelProvenBuild) -> None:
        self._build = build


def _store(**extra: str) -> dict[str, str]:
    keys = load_lab_rollout_keys()
    values = {
        "registry_url": f"http://{REG}",
        "registry_repository": "lab/omninode-runtime",
        "read_kubeconfig": base64.b64encode(b"placeholder").decode(),
        "deploy_kubeconfig": base64.b64encode(b"placeholder").decode(),
        "apply_command": "apply-lab-lane",
        "check_command": "lab-check",
        "status_command": "lab-status",
        "namespace": "fixture-namespace",
        **IMAGES,
    }
    store = {keys[name]: value for name, value in values.items()}
    store.update({keys[name]: value for name, value in extra.items()})
    return store


def _tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="fixture",
        tick_interval_ms=1000,
    )


def _alarms(runner: Runner) -> list[dict[str, Any]]:
    return [row for row in runner.rows if row["verdict"] == "stale_pins"]


def test_follower_pin_older_than_the_maximum_age_is_named_in_one_alarm() -> None:
    runner = Runner()
    handler = create_handler(
        reader=Reader(_store()), runner=runner, proven=Proven(PROVEN)
    )
    handler.handle(_tick(T0))
    handler.handle(_tick(T0 + timedelta(minutes=11)))

    (alarm,) = _alarms(runner)
    for named in (
        "lab-mac-jobs/fill-tick",
        "lab-landing/landing-tick",
        "lab-factory/health",
        STALE_HAND,
    ):
        assert named in alarm["detail"]
    assert "reading-hourly" not in alarm["detail"]
    assert "reconcile" not in alarm["detail"]


def test_follower_pin_namespaces_and_age_come_from_the_settings_store() -> None:
    runner = Runner()
    handler = create_handler(
        reader=Reader(
            _store(pin_namespaces="lab-checks, lab-landing", max_age_hours="200")
        ),
        runner=runner,
    )
    handler.handle(_tick(T0))
    assert _alarms(runner) == []

    runner = Runner()
    handler = create_handler(
        reader=Reader(_store(pin_namespaces="lab-factory")), runner=runner
    )
    handler.handle(_tick(T0))
    (alarm,) = _alarms(runner)
    assert "lab-factory/health" in alarm["detail"]
    assert "fill-tick" not in alarm["detail"]


def test_follower_pin_apply_carries_the_factory_image_of_the_proven_build() -> None:
    runner = Runner()
    handler = create_handler(
        reader=Reader(_store()), runner=runner, proven=Proven(PROVEN)
    )
    handler.handle(_tick(T0))

    (argv,) = runner.applies
    assert argv[argv.index("--factory-image") + 1] == f"{FACTORY}:{PROVEN}"


@pytest.mark.parametrize(
    ("factory_tags", "can_patch", "proven", "said"),
    [
        ((FRESH,), True, PROVEN, "lists no factory image"),
        ((PROVEN,), False, PROVEN, "may not patch"),
        ((PROVEN,), True, None, "no proven build"),
    ],
)
def test_follower_pin_without_a_factory_image_says_so_and_changes_nothing(
    factory_tags: tuple[str, ...], can_patch: bool, proven: str | None, said: str
) -> None:
    runner = Runner(factory_tags=factory_tags, can_patch=can_patch)
    handler = create_handler(
        reader=Reader(_store()), runner=runner, proven=Proven(proven)
    )
    handler.handle(_tick(T0))

    (argv,) = runner.applies
    assert "--factory-image" not in argv
    (rolled,) = [row for row in runner.rows if row["verdict"] == "rolled"]
    assert said in rolled["detail"]


def test_follower_pin_rollback_after_a_failed_apply_passes_no_factory_image() -> None:
    runner = Runner(fail_first_apply=True)
    handler = create_handler(
        reader=Reader(_store()), runner=runner, proven=Proven(PROVEN)
    )
    handler.handle(_tick(T0))

    first, rollback = runner.applies
    assert "--factory-image" in first
    assert "--factory-image" not in rollback


def test_follower_pin_a_following_namespace_passes_no_factory_image() -> None:
    runner = Runner()
    handler = create_handler(
        reader=Reader(_store()),
        runner=runner,
        proven=Proven(PROVEN),
        follows=Proven(NEWER),
    )
    handler.handle(_tick(T0))

    (argv,) = runner.applies
    assert "--factory-image" not in argv
