# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled roll keeps a held member, drains, moves the record writer last and starts once a day (OMN-27589 AC92).

The handler is the one the node's factory builds with the file records the host tick passes; only the commands it runs
(registry, cluster, apply, check, status) are a fixture.
"""

from __future__ import annotations

import base64
import json
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_apply,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
)

from .test_merged_not_running_omn28116 import _git

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 29, 6, 0, tzinfo=UTC)
OLD = "20261228T1000Z-aaaaaaaa"
NEW = "20261229T0100Z-bbbbbbbb"
NEWER = "20261229T0700Z-cccccccc"
NAMESPACE = "lab-under-test"
RUNTIME = "registry.example/lab/omninode-runtime"
FACTORY = "registry.example/lab/omninode-factory"
MAIN = "omninode-runtime"
HELD = "omninode-runtime-dev-bus-settings"
DELEGATION = "omninode-runtime-dev-bus-delegation"
WRITER = "onex-work-ledger-serve"
RUN = "11111111-2222-3333-4444-555555555555"
OPEN_RUN = f"2026-12-29 05:59:00 Command dispatched: node=node_delegate_skill_orchestrator correlation_id={RUN}\n"
ENDED_RUN = f"{OPEN_RUN}2026-12-29 05:59:30 delegation acceptance decision: decision=accept correlation_id={RUN}\n"


class Cluster:
    """The command runner: one namespace, its registry and the three declared commands."""

    def __init__(self) -> None:
        self.tags = [OLD, NEW]
        self.images = dict.fromkeys((MAIN, HELD, DELEGATION), (RUNTIME, OLD))
        self.images[WRITER] = (FACTORY, OLD)
        self.log = ""
        self.writer_fails = False
        self.changes: list[tuple[str, ...]] = []
        self.rows: list[dict[str, str]] = []
        self.store = {
            key: value
            for logical, key in load_lab_rollout_keys().items()
            if (
                value := {
                    "registry_url": "http://registry.example",
                    "registry_repository": "lab/omninode-runtime",
                    "read_kubeconfig": base64.b64encode(b"read").decode(),
                    "deploy_kubeconfig": base64.b64encode(b"deploy").decode(),
                    "apply_command": "apply-lab",
                    "check_command": "check-lab",
                    "status_command": "status-lab",
                    "namespace": NAMESPACE,
                    "image_runtime": RUNTIME,
                    "image_api": "registry.example/lab/onex-api",
                    "image_infra_migrate": "registry.example/lab/infra-migrate",
                    "image_cloud_migrate": "registry.example/lab/cloud-migrate",
                    "roll_window": "05:00-09:00",
                    "drain_log_since_seconds": "1800",
                }.get(logical)
            )
        }

    def read(self, key_name: str) -> str | None:
        return self.store.get(key_name)

    def _deployment(self, name: str) -> dict[str, object]:
        image, tag = self.images[name]
        container = "work-ledger-serve" if name == WRITER else "omninode-runtime"
        return {
            "kind": "Deployment",
            "metadata": {"name": name},
            "spec": {
                "replicas": 1,
                "template": {
                    "spec": {
                        "containers": [{"name": container, "image": f"{image}:{tag}"}]
                    }
                },
            },
            "status": {"readyReplicas": 1},
        }

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        out = ""
        code = 0
        if argv[0] == "curl":
            out = json.dumps({"tags": self.tags})
        elif argv[0] == "apply-lab":
            self.changes.append(argv)
            tag = argv[argv.index("--runtime-image") + 1].rpartition(":")[2]
            kept = {
                argv[i + 1].replace("dev-bus-", "omninode-runtime-dev-bus-")
                for i, a in enumerate(argv)
                if a == "--leave-out"
            }
            for name, (image, _) in self.images.items():
                if image == RUNTIME and name not in kept:
                    self.images[name] = (image, tag)
        elif argv[0] == "check-lab":
            out = json.dumps({"signin_ok": True, "answer_ok": True, "detail": ""})
        elif argv[0] == "status-lab":
            self.rows.append(json.loads(stdin or "{}"))
        elif "logs" in argv:
            out = self.log
        elif "set" in argv:
            self.changes.append(argv)
            name = argv[-2].partition("/")[2]
            image, _, tag = argv[-1].partition("=")[2].rpartition(":")
            self.images[name] = (image, tag)
        elif "rollout" in argv:
            if self.writer_fails and self.images[WRITER][1] != OLD:
                code = 1
        elif "configmap" in argv:
            out = ""
        elif "cronjobs" in argv:
            out = json.dumps({"items": []})
        elif "deployment" in argv:
            name = argv[argv.index("deployment") + 1]
            out = json.dumps(self._deployment(name)) if name in self.images else ""
        else:
            out = json.dumps({"items": [self._deployment(n) for n in self.images]})
        return ModelCommandResult(returncode=code, stdout=out, stderr="")

    def tag_of(self, name: str) -> str:
        return self.images[name][1]


def run_tick(cluster: Cluster, state: Path, at: datetime = NOW) -> tuple[str, str]:
    """One run as the host unit does it: a fresh handler over the records in the state directory."""
    handler = create_handler(
        reader=cluster,
        runner=cluster,
        clock=lambda: at,
        records=state,
    )
    event = handler.handle(
        ModelRuntimeTick(
            now=at,
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=at,
            correlation_id=uuid4(),
            scheduler_id="fixture",
            tick_interval_ms=1000,
        )
    )
    assert event is not None
    return event.outcome, event.detail


def hold(state: Path, member: str, expires_at: datetime) -> None:
    record = {
        "member": member,
        "owner": "lane-under-test",
        "expires_at": expires_at.isoformat(),
    }
    (state / "member-holds.json").write_text(json.dumps({"holds": [record]}))


def test_a_held_member_is_kept_and_the_record_writer_moves_last_and_alone(
    tmp_path: Path,
) -> None:
    cluster = Cluster()
    hold(tmp_path, HELD, NOW + timedelta(hours=2))

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.tag_of(HELD) == OLD
    assert cluster.tag_of(MAIN) == NEW
    assert cluster.tag_of(WRITER) == NEW
    assert [c[0] for c in cluster.changes] == ["apply-lab", "kubectl"]
    assert cluster.changes[-1][-2] == f"deployment/{WRITER}"
    (row,) = [r for r in cluster.rows if r["verdict"] == EnumRolloutVerdict.ROLLED]
    assert HELD in row["detail"]
    assert "lane-under-test" in row["detail"]


def test_an_expired_member_hold_keeps_nothing(tmp_path: Path) -> None:
    cluster = Cluster()
    hold(tmp_path, HELD, NOW - timedelta(minutes=1))

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.tag_of(HELD) == NEW


def test_a_hold_on_a_workload_the_apply_cannot_keep_applies_nothing(
    tmp_path: Path,
) -> None:
    cluster = Cluster()
    hold(tmp_path, "onex-api", NOW + timedelta(hours=2))

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "onex-api" in detail
    assert cluster.changes == []


def test_a_held_record_writer_stays(tmp_path: Path) -> None:
    cluster = Cluster()
    hold(tmp_path, WRITER, NOW + timedelta(hours=2))

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.tag_of(MAIN) == NEW
    assert cluster.tag_of(WRITER) == OLD


def test_running_delegations_hold_the_roll_until_they_end(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.log = OPEN_RUN

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed"
    assert RUN in detail
    assert cluster.changes == []

    cluster.log = ENDED_RUN
    run_tick(cluster, tmp_path, NOW + timedelta(minutes=10))

    assert cluster.tag_of(MAIN) == NEW


def test_the_roll_starts_once_a_day_inside_the_window(tmp_path: Path) -> None:
    cluster = Cluster()

    _, detail = run_tick(cluster, tmp_path, NOW.replace(hour=4))
    assert "outside the roll window" in detail
    assert cluster.changes == []

    run_tick(cluster, tmp_path)
    assert cluster.tag_of(MAIN) == NEW

    cluster.tags.append(NEWER)
    _, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=2))
    assert "already started" in detail
    assert cluster.tag_of(MAIN) == NEW

    run_tick(cluster, tmp_path, NOW + timedelta(days=1))
    assert cluster.tag_of(MAIN) == NEWER


@pytest.mark.parametrize("logical", ["roll_window", "drain_log_since_seconds"])
def test_an_unstored_window_or_drain_bound_applies_nothing_and_names_the_key(
    tmp_path: Path, logical: str
) -> None:
    cluster = Cluster()
    key = load_lab_rollout_keys()[logical]
    del cluster.store[key]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert key in detail
    assert cluster.changes == []


def test_a_record_writer_that_does_not_come_up_goes_back(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.writer_fails = True

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert WRITER in detail
    assert cluster.tag_of(WRITER) == OLD
    assert cluster.tag_of(MAIN) == NEW


def test_the_apply_leaves_a_held_members_directory_out(tmp_path: Path) -> None:
    """A real clone, archive and extraction; only the apply script's own run is recorded instead of run."""
    clone = tmp_path / "clone"
    for member in ("main", "main-b", "settings"):
        folder = clone / "k8s" / "lab" / f"dev-bus-{member}"
        folder.mkdir(parents=True)
        (folder / "kustomization.yaml").write_text("resources: []\n")
    (clone / "k8s" / "lab" / "apply.sh").write_text("exit 0\n")
    _git(clone, "init", "-q")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-q", "--no-verify", "-m", "overlay", at=NOW)
    seen: list[tuple[list[str], list[str]]] = []

    def run(argv: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> int:
        if argv[0] != "bash":
            return subprocess.run(
                argv, cwd=cwd, env=scrub_git_location_env(dict(env)), check=False
            ).returncode
        assert cwd is not None
        folders = sorted(p.name for p in (cwd / "k8s" / "lab").iterdir() if p.is_dir())
        seen.append((list(argv), folders))
        return 0

    code = runtime_lab_rollout_apply.main(
        [
            "--overlay-clone",
            str(clone),
            "--ref",
            "HEAD",
            "--script",
            "k8s/lab/apply.sh",
            "--namespace",
            NAMESPACE,
            "--scratch-root",
            str(tmp_path),
            "--leave-out",
            "dev-bus-main",
            "--runtime-image",
            f"{RUNTIME}:{NEW}",
        ],
        run=run,
    )

    assert code == 0
    ((command, folders),) = seen
    assert folders == ["dev-bus-main-b", "dev-bus-settings"]
    assert "--leave-out" not in command
