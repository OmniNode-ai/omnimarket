# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run held by a branch pin still moves the older factory-namespace CronJobs to the proven build (OMN-28116)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta

import pytest

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import ModelLabBranchPin
from tests.nodes.node_lab_rollout_scheduled_effect.test_follower_pin_omn28116 import (
    FACTORY,
    PROVEN,
    REG,
    RUNTIME,
    STALE,
    STALE_HAND,
    T0,
    Proven,
    Reader,
    Runner,
    _store,
    _tick,
)

pytestmark = pytest.mark.unit

LATER = "20261222T2300Z-dddddddd"
ISSUER = f"{REG}/lab/omninode-principal-issuer"

#: namespace -> CronJob -> container name -> image; ``init:`` marks an init container.
JOBS: dict[str, dict[str, dict[str, str]]] = {
    "lab-mac-jobs": {
        "fill-tick": {"fill": f"{FACTORY}:{STALE_HAND}"},
        "grant-audit": {
            "init:issue": f"{ISSUER}:{STALE}",
            "audit": f"{RUNTIME}:{STALE}",
        },
        "landing-metrics": {"metrics": f"{FACTORY}:{STALE}"},
    },
    "lab-checks": {
        "reading-hourly": {"reading": f"{FACTORY}:{STALE}@sha256:{'0' * 64}"},
        "already-newer": {"check": f"{FACTORY}:{LATER}"},
        "already-proven": {"check": f"{FACTORY}:{PROVEN}"},
        "reconcile": {"reconcile": "alpine/k8s:1.31.4"},
        # Older than the proven build, and listed as_declared: it changes broker topics and is moved by hand.
        "topic-provision-apply": {"check": f"{RUNTIME}:{STALE}"},
    },
    # Outside the namespaces the deploy login is asked about: left alone.
    "lab-landing": {"landing-tick": {"tick": f"{RUNTIME}:{STALE}"}},
}


@dataclass
class JobRunner(Runner):
    """The follower fixture's runner with named containers, recording every ``kubectl set image``."""

    moved: list[tuple[str, ...]] = field(default_factory=list)
    refuse: str = ""

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        if argv[0] == "kubectl" and "set" in argv:
            namespace = argv[argv.index("--namespace") + 1]
            target = argv[argv.index("image") + 1]
            if target == self.refuse:
                return ModelCommandResult(returncode=1, stderr="error: refused\n")
            self.moved.append(
                (namespace, target, *argv[argv.index("image") + 2 :]),
            )
            return ModelCommandResult(returncode=0, stdout="")
        if argv[0] == "kubectl" and "cronjobs" in argv and "can-i" not in argv:
            namespace = argv[argv.index("--namespace") + 1]
            items = []
            for name, containers in JOBS.get(namespace, {}).items():
                pod: dict[str, list[dict[str, str]]] = {
                    "containers": [],
                    "initContainers": [],
                }
                for container, image in containers.items():
                    kind = "containers"
                    if container.startswith("init:"):
                        kind, container = "initContainers", container[5:]
                    pod[kind].append({"name": container, "image": image})
                items.append(
                    {
                        "metadata": {"name": name},
                        "spec": {"jobTemplate": {"spec": {"template": {"spec": pod}}}},
                    }
                )
            return ModelCommandResult(returncode=0, stdout=json.dumps({"items": items}))
        return super().run(argv, env=env, stdin=stdin)


class Pin:
    def __init__(self) -> None:
        self._pin: ModelLabBranchPin | None = ModelLabBranchPin(
            namespace="fixture-namespace",
            tag=LATER,
            sha="a" * 40,
            base_tag=LATER,
            pinned_at=T0,
            until=T0 + timedelta(days=1),
        )

    def read(self) -> ModelLabBranchPin | None:
        return self._pin

    def write(self, pin: ModelLabBranchPin | None) -> None:
        self._pin = pin


def _run(runner: JobRunner, proven: str | None = PROVEN) -> tuple[str, str]:
    handler = create_handler(
        reader=Reader(_store()), runner=runner, proven=Proven(proven), pin=Pin()
    )
    event = handler.handle(_tick(T0))
    assert event is not None
    return event.outcome, str(event.detail)


def test_follower_pin_moves_older_factory_jobs_while_a_branch_pin_holds() -> None:
    runner = JobRunner()
    outcome, detail = _run(runner)
    assert sorted(runner.moved) == [
        ("lab-checks", "cronjob/reading-hourly", f"reading={FACTORY}:{PROVEN}"),
        ("lab-mac-jobs", "cronjob/fill-tick", f"fill={FACTORY}:{PROVEN}"),
        ("lab-mac-jobs", "cronjob/grant-audit", f"audit={RUNTIME}:{PROVEN}"),
    ]
    # The pinned namespace is still held: nothing was applied to it.
    assert runner.applies == []
    assert outcome == "completed"
    assert "no roll; branch pin" in detail
    assert "moved 3 CronJob(s)" in detail
    rows = [row for row in runner.rows if row["to_tag"] == PROVEN]
    assert len(rows) == 1
    assert "lab-mac-jobs/fill-tick" in rows[0]["detail"]


@pytest.mark.parametrize(
    ("can_patch", "proven", "said"),
    [
        (False, PROVEN, "may not patch"),
        (True, None, "no proven build"),
    ],
)
def test_follower_pin_under_a_branch_pin_says_why_it_moves_nothing(
    can_patch: bool, proven: str | None, said: str
) -> None:
    runner = JobRunner(can_patch=can_patch)
    outcome, detail = _run(runner, proven)
    assert runner.moved == []
    assert runner.applies == []
    assert outcome == "completed"
    assert said in detail


def test_follower_pin_move_refused_for_one_job_fails_the_run_and_moves_the_rest() -> (
    None
):
    runner = JobRunner(refuse="cronjob/fill-tick")
    outcome, detail = _run(runner)
    assert [move[1] for move in sorted(runner.moved)] == [
        "cronjob/reading-hourly",
        "cronjob/grant-audit",
    ]
    assert outcome == "failed"
    assert "lab-mac-jobs/fill-tick" in detail


def test_follower_pin_under_a_branch_pin_leaves_the_topic_apply_job() -> None:
    runner = JobRunner()
    outcome, detail = _run(runner)
    assert ("lab-checks", "cronjob/reading-hourly") in [m[:2] for m in runner.moved]
    assert "cronjob/topic-provision-apply" not in [m[1] for m in runner.moved]
    assert "topic-provision-apply" not in detail
    assert outcome == "completed"
