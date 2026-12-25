# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime Deployment whose image lacks a merged runtime change older than the bound raises one row (OMN-27589 AC14).

The history reader runs against a real git repository with fixed commit times; the registry and the cluster are fixtures.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileBranchPin,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelLabBranchPin,
)

from .test_merged_not_running_omn28116 import (
    NODE_A,
    REG,
    T0,
    Reader,
    Runner,
    _git,
    _store,
)

pytestmark = pytest.mark.unit

RUNNING_TAG = "20261223T1653Z-build"


class DeploymentRunner(Runner):
    """The fixture cluster with one runtime Deployment, and no CronJob."""

    def __init__(self, commit: str) -> None:
        super().__init__({}, {f"runtime:{RUNNING_TAG}": commit})

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        if argv[0] != "kubectl" or "deployments,cronjobs" not in argv:
            return super().run(argv, env=env, stdin=stdin)
        container = {"name": "runtime", "image": f"{REG}/lab/runtime:{RUNNING_TAG}"}
        item = {
            "kind": "Deployment",
            "metadata": {"name": "omninode-runtime"},
            "spec": {
                "replicas": 1,
                "template": {"spec": {"containers": [container]}},
            },
        }
        return ModelCommandResult(returncode=0, stdout=json.dumps({"items": [item]}))


def _commit(repo: Path, path: str, subject: str, at: datetime) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a") as handle:
        handle.write(f"# {subject}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-verify", "-m", subject, at=at)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    """origin/dev holds, after the built commit, a 3 h old runtime change, a 10 min old one and a docs change."""
    clone = tmp_path / "omnimarket"
    clone.mkdir()
    _git(clone, "init", "-q")
    handler = f"src/omnimarket/nodes/{NODE_A}/handler.py"
    built = _commit(clone, handler, "seed", T0 - timedelta(hours=20))
    old = _commit(clone, handler, "fix: older change", T0 - timedelta(hours=3))
    newest = _commit(
        clone,
        "src/omnimarket/other.py",
        "fix: newest | change",
        T0 - timedelta(minutes=10),
    )
    docs = _commit(clone, "docs/note.md", "docs: note", T0 - timedelta(minutes=5))
    _git(clone, "update-ref", "refs/remotes/origin/dev", docs)
    return tmp_path, built, old, newest


def _run(
    runner: Runner,
    registry_root: Path,
    at: tuple[datetime, ...] = (T0,),
    pin: FileBranchPin | None = None,
    **extra: str,
) -> list[dict[str, Any]]:
    handler = create_handler(
        reader=Reader(_store(**extra)),
        runner=runner,
        registry_root=registry_root,
        pin=pin,
    )
    for now in at:
        handler.handle(
            ModelRuntimeTick(
                now=now,
                tick_id=uuid4(),
                sequence_number=1,
                scheduled_at=now,
                correlation_id=uuid4(),
                scheduler_id="fixture",
                tick_interval_ms=1000,
            )
        )
    return [row for row in runner.rows if row["verdict"] == "merged_not_running"]


def test_deployment_merged_not_running_names_the_newest_change_and_the_tag(
    repo: tuple[Path, str, str, str],
) -> None:
    root, built, _, newest = repo

    (row,) = _run(DeploymentRunner(built), root, at=(T0, T0 + timedelta(minutes=11)))

    assert row["namespace"] == "fixture-namespace"
    assert row["from_tag"] == RUNNING_TAG
    detail = row["detail"]
    assert "omninode-runtime" in detail
    assert RUNNING_TAG in detail
    assert newest[:10] in detail
    assert "fix: newest / change" in detail
    assert "docs: note" not in detail
    assert "older than 1 h" in detail


def test_deployment_merged_not_running_waits_for_the_bound(
    repo: tuple[Path, str, str, str],
) -> None:
    root, _, old, _ = repo

    assert _run(DeploymentRunner(old), root) == []
    (row,) = _run(DeploymentRunner(old), root, at=(T0 + timedelta(hours=1),))
    assert RUNNING_TAG in row["detail"]


def test_deployment_merged_not_running_bound_is_overridden_by_the_store(
    repo: tuple[Path, str, str, str],
) -> None:
    root, built, _, _ = repo

    assert _run(DeploymentRunner(built), root, runtime_merged_max_age_hours="4") == []
    (row,) = _run(DeploymentRunner(built), root, runtime_merged_max_age_hours="2")
    assert "older than 2 h" in row["detail"]


def test_deployment_merged_not_running_is_silent_for_a_current_image(
    repo: tuple[Path, str, str, str],
) -> None:
    root, _, _, newest = repo

    assert _run(DeploymentRunner(newest), root, at=(T0 + timedelta(hours=9),)) == []


def test_deployment_merged_not_running_names_an_unreadable_image(
    repo: tuple[Path, str, str, str],
) -> None:
    root = repo[0]

    (row,) = _run(DeploymentRunner("f" * 40), root)

    assert "omninode-runtime unread" in row["detail"]
    assert RUNNING_TAG in row["detail"]


def test_deployment_merged_not_running_counts_only_changes_after_a_branch_pin(
    repo: tuple[Path, str, str, str], tmp_path: Path
) -> None:
    """A branch build carries every dev merge up to its pin time, which its revision label does not show."""
    root, built, _, _ = repo
    pin = FileBranchPin(tmp_path / "pin.json")
    pin.write(
        ModelLabBranchPin(
            namespace="fixture-namespace",
            tag=RUNNING_TAG,
            sha=built,
            base_tag="base",
            pinned_at=T0 - timedelta(hours=1),
            until=T0 + timedelta(hours=5),
        )
    )

    assert _run(DeploymentRunner(built), root, pin=pin) == []
    (row,) = _run(DeploymentRunner(built), root, pin=pin, at=(T0 + timedelta(hours=1),))
    assert "fix: newest / change" in row["detail"]
