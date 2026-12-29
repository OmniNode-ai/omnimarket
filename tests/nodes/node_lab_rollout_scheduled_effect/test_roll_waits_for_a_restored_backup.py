# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scheduled roll that brings new schema steps applies only after the day's restored database backup (OMN-27589 AC91).

The gate runs with the contract's own declarations; the registry, the cluster and the clones are fixtures, except for
the two tests that run the git reader against a real repository and the production composition over a fake runner.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect import runtime_lab_rollout_tick
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FilePinAlarm,
    LabRolloutContext,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_schema_backup_gate import (
    HandlerSchemaBackupGate,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
)

from .test_golden_chain_lab_rollout_scheduled import SETTINGS, Rig, make_ports, tick

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
OLD_TAG = "20261222T1000Z-aaaaaaaa"
NEW_TAG = "20261223T0100Z-bbbbbbbb"
OVERLAY = SETTINGS.model_copy(update={"namespace": "ns-under-test"})
TIER_LINE = (
    "COPY 20261223T100700Z of db-under-test: 3856052 kB, restored once with equal rows"
)
MEMBERS_LINE = "COPY 20261223T043000Z of apps/db-under-test: 54155160 kB, unpacked, verified and started once"
DECLARED = {
    "tier-database": json.dumps(
        {
            "namespace": "ns-under-test",
            "job_label": "database-backup",
            "container": "copy",
        }
    ),
    "members-database": json.dumps(
        {
            "namespace": "ns-jobs",
            "job_label": "database-backup-members",
            "container": "copy",
        }
    ),
}
INFRA_LABEL = "com.omninode.dev_build.infra_head"
RUNTIME_LABEL = "com.omninode.omnimarket_vcs_ref"


class Lab:
    """The registry, the clones and the cluster as the gate's commands see them.

    ``new_files`` are the schema files each clone gained between the two revisions; ``jobs`` and ``logs`` are the backup
    Jobs; ``declared`` is the rolled namespace's ConfigMap.
    """

    def __init__(
        self,
        new_files: dict[str, tuple[str, ...]] | None = None,
        *,
        same_layers: bool = False,
        bundle_changed: bool = False,
        unlabelled: bool = False,
        registry_down: bool = False,
    ) -> None:
        self.new_files = new_files or {}
        self.same_layers = same_layers
        self.bundle_changed = bundle_changed
        self.unlabelled = unlabelled
        self.registry_down = registry_down
        self.declared: dict[str, dict[str, str]] = dict(DECLARED)
        self.jobs: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.logs: dict[str, str] = {}
        self.jobs_refused = False

    def add(
        self,
        namespace: str,
        label: str,
        name: str,
        log: str,
        *,
        completed_at: datetime = T0 - timedelta(hours=1),
        succeeded: bool = True,
    ) -> None:
        status: dict[str, Any] = {"succeeded": 1} if succeeded else {"failed": 1}
        status["completionTime"] = completed_at.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.jobs.setdefault((namespace, label), []).append(
            {"metadata": {"name": name}, "status": status}
        )
        self.logs[name] = log

    def _registry(self, url: str) -> ModelCommandResult:
        if self.registry_down:
            return ModelCommandResult(returncode=22, stdout="", stderr="not found")
        repository, _, ref = url.split("/v2/", 1)[1].rpartition("/")
        if repository.endswith("/manifests"):
            same = self.same_layers or (
                "cloud-migrate" in repository and not self.bundle_changed
            )
            layer = repository if same else f"{repository}:{ref}"
            body = {
                "config": {"digest": f"sha256:{ref}"},
                "layers": [{"digest": layer}],
            }
            return ModelCommandResult(returncode=0, stdout=json.dumps(body))
        commit = ("a" if ref.endswith(OLD_TAG) else "b") * 40
        labels = {} if self.unlabelled else {INFRA_LABEL: commit, RUNTIME_LABEL: commit}
        return ModelCommandResult(
            returncode=0, stdout=json.dumps({"config": {"Labels": labels}})
        )

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        if argv[0] == "curl":
            return self._registry(argv[-1])
        if argv[0] == "git":
            if "diff" not in argv:
                return ModelCommandResult(returncode=0, stdout="")
            clone = Path(argv[2]).name
            return ModelCommandResult(
                returncode=0, stdout="\n".join(self.new_files.get(clone, ()))
            )
        namespace = argv[argv.index("--namespace") + 1]
        if "configmap" in argv:
            data = self.declared if namespace == "ns-under-test" else {}
            body = json.dumps({"data": data}) if data else ""
            return ModelCommandResult(returncode=0, stdout=body)
        if self.jobs_refused:
            return ModelCommandResult(returncode=1, stdout="", stderr="forbidden")
        if "jobs" in argv:
            label = argv[argv.index("--selector") + 1].split("=", 1)[1]
            items = self.jobs.get((namespace, label), [])
            return ModelCommandResult(returncode=0, stdout=json.dumps({"items": items}))
        job = argv[argv.index("logs") + 1].removeprefix("job/")
        return ModelCommandResult(returncode=0, stdout=self.logs[job])


NEW_STEPS = {"omnibase_infra": ("docker/migrations/forward/900_new.sql",)}


def _backed_up(lab: Lab) -> Lab:
    lab.add("ns-under-test", "database-backup", "tier-today", TIER_LINE)
    lab.add(
        "ns-jobs",
        "database-backup-members",
        "members-today",
        f"read back postgres: 6 tables, 0 rows\n{MEMBERS_LINE}",
    )
    return lab


class Settings:
    """A store that answers for the registry, the images and the read login."""

    def read(self, key_name: str) -> str | None:
        keys = load_lab_rollout_keys()
        values = {
            keys["registry_url"]: "https://registry.example.invalid",
            keys["read_kubeconfig"]: base64.b64encode(b"fixture").decode(),
            **{keys[name]: ref for name, ref in IMAGES.items()},
        }
        return values.get(key_name)


def _gate(lab: Lab) -> HandlerSchemaBackupGate:
    ctx = LabRolloutContext(Settings(), load_lab_rollout_keys(), lab)
    return HandlerSchemaBackupGate(ctx=ctx, registry_root=Path("/clones"))


def _rig(lab: Lab, **extra: Any) -> Rig:
    rig = make_ports(
        tags=(NEW_TAG, OLD_TAG),
        images=(ModelWorkloadImage(image="runtime", tag=OLD_TAG),),
    )
    ports = replace(rig.ports, backup_gate=_gate(lab), **extra)
    return Rig(ports=ports, applier=rig.applier, status=rig.status)


def _run(rig: Rig, at: datetime = T0, handler: Any = None) -> Any:
    handler = handler or HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY)
    event = handler.handle(tick(at))
    assert event is not None
    return event


def _held(rig: Rig) -> str:
    assert rig.applier.applied == []
    (row,) = rig.status.rows
    assert row.verdict is EnumRolloutVerdict.HELD
    assert (row.from_tag, row.to_tag) == (OLD_TAG, NEW_TAG)
    assert "nothing was changed" in row.detail
    assert "|" not in row.detail
    return row.detail


def test_a_restored_backup_of_the_day_lets_new_schema_steps_roll() -> None:
    rig = _rig(_backed_up(Lab(NEW_STEPS)))

    event = _run(rig)

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]
    assert event.outcome == "completed"


def test_with_no_backup_it_holds_with_one_row_naming_each_missing_one() -> None:
    rig = _rig(Lab(NEW_STEPS))

    event = _run(rig)

    assert event.outcome == "completed"
    detail = _held(rig)
    assert "tier-database: no backup Job completed on 2026-12-23" in detail
    assert "members-database: no backup Job completed on 2026-12-23" in detail
    assert "image_infra_migrate: 1 schema files" in detail


def test_one_missing_database_is_enough_to_hold_and_only_it_is_named() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    del lab.jobs[("ns-jobs", "database-backup-members")]
    rig = _rig(lab)

    _run(rig)

    detail = _held(rig)
    assert "members-database" in detail
    assert "tier-database" not in detail


def test_a_succeeded_job_that_read_no_restore_back_does_not_count() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.logs["members-today"] = "18:07:10 the unpacked files are removed"
    rig = _rig(lab)

    _run(rig)

    assert "members-database: no Job of 2026-12-23 read its restore back" in _held(rig)


@pytest.mark.parametrize(
    ("completed_at", "succeeded"),
    [(T0 - timedelta(days=1), True), (T0 - timedelta(hours=1), False)],
    ids=["yesterdays", "failed"],
)
def test_yesterdays_or_a_failed_backup_does_not_count(
    completed_at: datetime, succeeded: bool
) -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    del lab.jobs[("ns-under-test", "database-backup")]
    lab.add(
        "ns-under-test",
        "database-backup",
        "tier-other",
        TIER_LINE,
        completed_at=completed_at,
        succeeded=succeeded,
    )
    rig = _rig(lab)

    _run(rig)

    assert "tier-database" in _held(rig)


def test_a_later_job_without_a_restore_does_not_hide_an_earlier_restored_one() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.add(
        "ns-jobs",
        "database-backup-members",
        "members-sizes",
        "sizes are read",
        completed_at=T0 - timedelta(minutes=5),
    )
    rig = _rig(lab)

    _run(rig)

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]


@pytest.mark.parametrize(
    "lab",
    [Lab(), Lab(same_layers=True, unlabelled=True)],
    ids=["no-new-files", "same-layers"],
)
def test_an_image_with_no_new_schema_steps_rolls_without_a_backup(lab: Lab) -> None:
    rig = _rig(lab)

    _run(rig)

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]


@pytest.mark.parametrize(
    "lab",
    [Lab(unlabelled=True), Lab(bundle_changed=True), Lab(registry_down=True)],
    ids=["no-revision", "bundle-changed", "registry-unread"],
)
def test_schema_steps_that_cannot_be_ruled_out_wait_for_a_backup(lab: Lab) -> None:
    rig = _rig(lab)

    _run(rig)

    assert "tier-database" in _held(rig)


def test_an_unreadable_backup_list_holds_and_fails_the_run() -> None:
    lab = Lab(NEW_STEPS)
    lab.jobs_refused = True
    rig = _rig(lab)

    event = _run(rig)

    assert event.outcome == "failed"
    assert (
        "tier-database: its backup Jobs could not be read (LabRolloutCommandError)"
        in _held(rig)
    )


def test_a_namespace_with_no_declared_backup_holds() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.declared = {}
    rig = _rig(lab)

    _run(rig)

    detail = _held(rig)
    assert "no database backup is declared for namespace ns-under-test" in detail
    assert "rollout-required-backups" in detail


def test_the_row_is_written_once_per_cause_across_processes_and_the_roll_follows(
    tmp_path: Path,
) -> None:
    keeper = tmp_path / "backup-wait-alarm.json"
    lab = Lab(NEW_STEPS)
    rig = _rig(lab, backup_alarm=FilePinAlarm(keeper))

    _run(rig)
    _run(rig, T0 + timedelta(hours=2))
    _held(rig)

    _backed_up(lab)
    _run(rig, T0 + timedelta(hours=3))

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]
    assert not keeper.exists()


def test_the_gate_names_only_new_schema_files_of_a_real_repository(
    tmp_path: Path,
) -> None:
    clone = tmp_path / "omnimarket"
    clone.mkdir()

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@x.invalid")
        return subprocess.run(
            ("git", "-C", str(clone), *identity, *args),
            check=True,
            capture_output=True,
            text=True,
            env=scrub_git_location_env(os.environ),
        ).stdout.strip()

    def commit(path: str) -> str:
        target = clone / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("select 1;\n")
        git("add", "-A")
        git("commit", "-q", "--no-verify", "-m", path)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    first = commit("README.md")
    code = commit("src/omnimarket/nodes/node_x/handler.py")
    schema = commit("src/omnimarket/nodes/node_x/migrations/0001_x.sql")

    class Runner:
        def run(
            self,
            argv: tuple[str, ...],
            *,
            env: Mapping[str, str],
            stdin: str | None = None,
        ) -> ModelCommandResult:
            done = subprocess.run(
                list(argv),
                capture_output=True,
                text=True,
                check=False,
                env=scrub_git_location_env(os.environ),
            )
            return ModelCommandResult(
                returncode=done.returncode, stdout=done.stdout, stderr=done.stderr
            )

    ctx = LabRolloutContext(Settings(), load_lab_rollout_keys(), Runner())
    gate = HandlerSchemaBackupGate(ctx=ctx, registry_root=tmp_path)
    source = next(
        s
        for s in gate.declared_settings().schema_sources
        if s.clone_name == "omnimarket"
    )

    assert gate._changed(source, first, code) == []
    assert gate._changed(source, code, schema) == [
        "src/omnimarket/nodes/node_x/migrations/0001_x.sql"
    ]


IMAGES = {
    "image_runtime": "registry.example.invalid/lab/runtime",
    "image_api": "registry.example.invalid/lab/api",
    "image_infra_migrate": "registry.example.invalid/lab/infra-migrate",
    "image_cloud_migrate": "registry.example.invalid/lab/cloud-migrate",
}


@dataclass
class ClusterRunner:
    """The registry and the cluster as the production ports call them; the bundle images change with the tag."""

    jobs: list[dict[str, Any]] = field(default_factory=list)
    log: str = ""
    applied: list[tuple[str, ...]] = field(default_factory=list)
    reads: list[tuple[str, ...]] = field(default_factory=list)

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        def answer(body: object) -> ModelCommandResult:
            return ModelCommandResult(
                returncode=0,
                stdout=body if isinstance(body, str) else json.dumps(body),
            )

        exe, url = argv[0], argv[-1]
        if exe == "curl" and url.endswith("/tags/list"):
            return answer({"tags": [NEW_TAG, OLD_TAG]})
        if exe == "curl" and "/manifests/" in url:
            return answer(
                {"config": {"digest": "sha256:c"}, "layers": [{"digest": url}]}
            )
        if exe == "curl":
            return answer({"config": {"Labels": {}}})
        if exe == "kubectl" and "jobs" in argv:
            self.reads.append(argv)
            return answer({"items": self.jobs})
        if exe == "kubectl" and "logs" in argv:
            self.reads.append(argv)
            return answer(self.log)
        if exe == "kubectl" and "rollout-required-backups" in argv:
            self.reads.append(argv)
            return answer({"data": {"tier-database": DECLARED["tier-database"]}})
        if exe == "kubectl" and "configmap" in argv:
            return answer("")
        if exe == "kubectl":
            containers = [{"image": f"{ref}:{OLD_TAG}"} for ref in IMAGES.values()]
            item = {
                "spec": {"template": {"spec": {"containers": containers}}},
                "status": {"readyReplicas": 1},
            }
            return answer({"items": [item]})
        if exe == "apply":
            self.applied.append(argv)
        if exe == "check":
            return answer({"signin_ok": True, "answer_ok": True})
        return answer("")


def test_the_production_composition_reads_the_cluster_jobs_before_it_applies() -> None:
    keys = load_lab_rollout_keys()
    kubeconfig = base64.b64encode(b"fixture").decode()
    values = {
        keys[name]: value
        for name, value in {
            "registry_url": "https://registry.example.invalid",
            "registry_repository": "lab/runtime",
            "read_kubeconfig": kubeconfig,
            "deploy_kubeconfig": kubeconfig,
            "apply_command": "apply",
            "check_command": "check",
            "status_command": "status",
            "namespace": "ns-under-test",
            **IMAGES,
        }.items()
    }

    class Store:
        def read(self, key_name: str) -> str | None:
            return values.get(key_name)

    held = ClusterRunner()
    event = create_handler(reader=Store(), runner=held).handle(tick(T0))

    assert event is not None
    assert "waits for a restored database backup" in event.detail
    assert held.applied == []
    assert any(
        "ns-under-test" in argv and "app.kubernetes.io/name=database-backup" in argv
        for argv in held.reads
    )

    backed = ClusterRunner(
        jobs=[
            {
                "metadata": {"name": "database-backup-1"},
                "status": {"succeeded": 1, "completionTime": "2026-12-23T10:30:00Z"},
            }
        ],
        log=TIER_LINE,
    )
    create_handler(reader=Store(), runner=backed).handle(tick(T0))

    assert len(backed.applied) == 1
    assert any("job/database-backup-1" in argv for argv in backed.reads)


def test_the_host_tick_keeps_the_row_in_its_state_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    class StopError(Exception):
        pass

    def capture(**kwargs: object) -> None:
        seen.update(kwargs)
        raise StopError

    monkeypatch.setattr(runtime_lab_rollout_tick, "create_handler", capture)

    with pytest.raises(StopError):
        runtime_lab_rollout_tick.run_once(
            environ={"PATH": "/usr/bin"},
            now=T0,
            state_dir=tmp_path,
            command_timeout_s=5,
        )

    assert isinstance(seen["backup_alarm"], FilePinAlarm)
