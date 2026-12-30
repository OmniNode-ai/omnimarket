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
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_roll_gate import (
    ROLL_DAY_FILE,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_schema_backup_gate import (
    HandlerSchemaBackupGate,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelSchemaBackupRequest,
)

from .test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    FakeStatus,
    Rig,
    make_ports,
    tick,
)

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
        self.jobs_refused_in: set[str] = set()
        self.logs_refused: set[str] = set()
        self.declaration_refused = False
        self.commits: dict[str, str] = {OLD_TAG: "a" * 40, NEW_TAG: "b" * 40}
        self.labelled: dict[str, tuple[str, ...]] = {}
        self.multi_arch = False
        self.no_layers = False
        self.calls: list[tuple[str, ...]] = []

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
        if repository.endswith("/manifests") and self.multi_arch:
            if not ref.startswith("sha256:"):
                entries = [
                    {"digest": "sha256:attest", "platform": {"os": "unknown"}},
                    {"digest": f"sha256:{ref}", "platform": {"os": "linux"}},
                ]
                body = {"manifests": entries}
                return ModelCommandResult(returncode=0, stdout=json.dumps(body))
            if ref == "sha256:attest":
                return ModelCommandResult(returncode=22, stdout="", stderr="attest")
            ref = ref.removeprefix("sha256:")
        if repository.endswith("/manifests"):
            same = self.same_layers or (
                "cloud-migrate" in repository and not self.bundle_changed
            )
            layer = repository if same else f"{repository}:{ref}"
            body = {
                "config": {"digest": f"sha256:{ref}"},
                "layers": [] if self.no_layers else [{"digest": layer}],
            }
            return ModelCommandResult(returncode=0, stdout=json.dumps(body))
        tag = ref.rpartition(":")[2]
        names = () if self.unlabelled else (INFRA_LABEL, RUNTIME_LABEL)
        labels = dict.fromkeys(self.labelled.get(tag, names), self.commits[tag])
        return ModelCommandResult(
            returncode=0, stdout=json.dumps({"config": {"Labels": labels}})
        )

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        self.calls.append(argv)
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
            if self.declaration_refused:
                return ModelCommandResult(returncode=1, stdout="", stderr="forbidden")
            data = self.declared if namespace == "ns-under-test" else {}
            if not data and "--ignore-not-found" not in argv:
                return ModelCommandResult(returncode=1, stdout="", stderr="NotFound")
            body = json.dumps({"data": data}) if data else "\n"
            return ModelCommandResult(returncode=0, stdout=body)
        if self.jobs_refused or ("jobs" in argv and namespace in self.jobs_refused_in):
            return ModelCommandResult(returncode=1, stdout="", stderr="forbidden")
        if "jobs" in argv:
            label = argv[argv.index("--selector") + 1].split("=", 1)[1]
            items = self.jobs.get((namespace, label), [])
            return ModelCommandResult(returncode=0, stdout=json.dumps({"items": items}))
        job = argv[argv.index("logs") + 1].removeprefix("job/")
        if job in self.logs_refused:
            return ModelCommandResult(returncode=1, stdout="", stderr="forbidden")
        tail = next(int(a.split("=")[1]) for a in argv if a.startswith("--tail="))
        lines = self.logs[job].splitlines()
        return ModelCommandResult(
            returncode=0, stdout="\n".join(lines[-tail:] if tail >= 0 else lines)
        )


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


class GitRunner:
    """Runs the gate's git commands for real."""

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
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


@dataclass(frozen=True)
class _Repository:
    path: Path

    def run(self, *args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@x.invalid")
        return subprocess.run(
            ("git", "-C", str(self.path), *identity, *args),
            check=True,
            capture_output=True,
            text=True,
            env=scrub_git_location_env(os.environ),
        ).stdout.strip()

    def commit(self, files: Mapping[str, str]) -> str:
        for name, text in files.items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.run("add", "-A")
        self.run("commit", "-q", "--no-verify", "-m", "c")
        return self.run("rev-parse", "HEAD")


def _repository(path: Path) -> _Repository:
    path.mkdir()
    repository = _Repository(path)
    repository.run("init", "-q")
    return repository


def test_the_gate_names_only_new_schema_files_of_a_real_repository(
    tmp_path: Path,
) -> None:
    git = _repository(tmp_path / "omnimarket")
    first = git.commit({"README.md": "a"})
    code = git.commit({"src/omnimarket/nodes/node_x/handler.py": "a"})
    schema = git.commit({"src/omnimarket/nodes/node_x/migrations/0001_x.sql": "a"})

    ctx = LabRolloutContext(Settings(), load_lab_rollout_keys(), GitRunner())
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
    labelled: bool = False
    statuses: int = 0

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
            repository, _, ref = url.rpartition("/manifests/")
            layer = repository if self.labelled and "cloud" in url else url
            return answer(
                {"config": {"digest": f"sha256:{ref}"}, "layers": [{"digest": layer}]}
            )
        if exe == "curl":
            commit = ("a" if url.endswith(OLD_TAG) else "b") * 40
            labels = {INFRA_LABEL: commit, RUNTIME_LABEL: commit}
            return answer({"config": {"Labels": labels if self.labelled else {}}})
        if exe == "status":
            self.statuses += 1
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


# ---------------------------------------------------------------------------
# A backup that cannot be read is never taken for a good one
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "break_it",
    [
        lambda lab: setattr(lab, "declaration_refused", True),
        lambda lab: lab.declared.update({"tier-database": "not json"}),
    ],
    ids=["refused", "malformed"],
)
def test_an_unreadable_backup_declaration_holds_and_fails_the_run(
    break_it: Any,
) -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    break_it(lab)
    rig = _rig(lab)

    event = _run(rig)

    assert event.outcome == "failed"
    assert "the backup declaration could not be read" in _held(rig)


def test_an_unreadable_job_log_holds_and_fails_the_run() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.logs_refused = {"members-today"}
    rig = _rig(lab)

    event = _run(rig)

    assert event.outcome == "failed"
    assert "members-database: no restore line could be read" in _held(rig)


def test_one_unreadable_log_does_not_hide_an_older_restored_job() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.add(
        "ns-jobs",
        "database-backup-members",
        "members-later",
        "",
        completed_at=T0 - timedelta(minutes=5),
    )
    lab.logs_refused = {"members-later"}
    rig = _rig(lab)

    _run(rig)

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]


def test_a_read_failure_of_one_database_is_not_cleared_by_the_next() -> None:
    lab = Lab(NEW_STEPS)
    lab.jobs_refused_in = {"ns-jobs"}
    rig = _rig(lab)

    event = _run(rig)

    assert event.outcome == "failed"
    assert "tier-database: no backup Job completed" in _held(rig)


def test_a_backup_read_and_found_without_a_restore_is_a_completed_run() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.logs["members-today"] = "sizes are read"
    rig = _rig(lab)

    assert _run(rig).outcome == "completed"


@pytest.mark.parametrize(
    "log",
    ["the copy was not restored", "the files could not be unpacked"],
    ids=["restored", "unpacked"],
)
def test_a_line_that_only_mentions_a_restore_does_not_count(log: str) -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.logs["members-today"] = log
    rig = _rig(lab)

    _run(rig)

    assert "members-database" in _held(rig)


def test_the_log_is_read_from_the_declared_container_to_the_declared_depth() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    lab.logs["members-today"] = MEMBERS_LINE + "\nlater line" * 39
    rig = _rig(lab)

    _run(rig)

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]
    logs = [argv for argv in lab.calls if "logs" in argv]
    assert logs
    for argv in logs:
        assert argv[argv.index("--container") + 1] == "copy"
        assert "--tail=40" in argv


# ---------------------------------------------------------------------------
# The day of a backup is the contract's time zone's
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("at", "completed"),
    [
        (T0, "2026-12-23T00:30:00Z"),
        (T0, "2026-12-22T22:00:00-05:00"),
        (datetime.fromisoformat("2026-12-22T22:00:00-05:00"), "2026-12-23T01:00:00Z"),
    ],
    ids=["early-in-the-day", "job-offset", "tick-offset"],
)
def test_the_day_is_the_declared_time_zones(at: datetime, completed: str) -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    for items in lab.jobs.values():
        for item in items:
            item["status"]["completionTime"] = completed
    rig = _rig(lab)

    _run(rig, at)

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]


# ---------------------------------------------------------------------------
# Which files and revisions are compared
# ---------------------------------------------------------------------------


def _steps(lab: Lab) -> tuple[str, ...]:
    request = ModelSchemaBackupRequest(
        namespace="ns-under-test", from_tag=OLD_TAG, to_tag=NEW_TAG, at=T0
    )
    return _gate(lab).handle(request).new_steps


def _compared(lab: Lab) -> dict[str, tuple[str, str]]:
    found = {}
    for argv in lab.calls:
        if argv[0] == "git" and "diff" in argv:
            end = argv.index("--")
            found[Path(argv[2]).name] = (argv[end - 2], argv[end - 1])
    return found


def test_both_clones_are_compared_between_the_labelled_revisions() -> None:
    lab = Lab(NEW_STEPS)
    lab.commits = {OLD_TAG: "c" * 40, NEW_TAG: "d" * 40}

    _steps(lab)

    assert _compared(lab) == {
        "omnimarket": ("c" * 40, "d" * 40),
        "omnibase_infra": ("c" * 40, "d" * 40),
    }


@pytest.mark.parametrize("label", [None, "unknown"], ids=["absent", "not-a-commit"])
def test_only_the_runtime_image_may_take_its_revision_from_the_tag(
    label: str | None,
) -> None:
    lab = Lab(unlabelled=label is None)
    if label:
        lab.commits = {OLD_TAG: label, NEW_TAG: label}

    steps = _steps(lab)

    assert _compared(lab) == {"omnimarket": ("aaaaaaaa", "bbbbbbbb")}
    assert steps == ("image_infra_migrate: no source revision to compare",)


@pytest.mark.parametrize("missing", [OLD_TAG, NEW_TAG], ids=["before", "after"])
def test_a_revision_missing_on_either_side_counts_as_new_steps(missing: str) -> None:
    lab = Lab()
    lab.labelled = {missing: ()}

    assert "image_infra_migrate: no source revision to compare" in _steps(lab)


def test_images_built_from_one_revision_bring_no_new_steps() -> None:
    lab = Lab(NEW_STEPS)
    lab.commits = {OLD_TAG: "c" * 40, NEW_TAG: "c" * 40}

    assert _steps(lab) == ()
    assert _compared(lab) == {}


def test_a_manifest_that_lists_no_layers_is_not_taken_for_unchanged() -> None:
    lab = Lab(NEW_STEPS)
    lab.no_layers = True

    assert any(step.startswith("image_infra_migrate: 1 schema") for step in _steps(lab))


def test_a_multi_platform_image_is_read_at_its_platform_manifest() -> None:
    lab = Lab(NEW_STEPS)
    lab.multi_arch = True

    assert _steps(lab) == (
        "image_infra_migrate: 1 schema files (docker/migrations/forward/900_new.sql)",
    )


def test_the_registry_is_asked_for_manifests_and_a_refusal_fails_the_read() -> None:
    lab = Lab(NEW_STEPS)

    _steps(lab)

    for argv in (a for a in lab.calls if a[0] == "curl"):
        assert {"--fail", "--location"} <= set(argv)
        accept = argv[argv.index("--header") + 1]
        assert "application/vnd.oci.image.index.v1+json" in accept
        assert "application/vnd.docker.distribution.manifest.v2+json" in accept


@pytest.mark.parametrize(
    ("clone", "added", "modified"),
    [
        (
            "omnibase_infra",
            ["docker/migrations/forward/0001.sql", "docker/migrations/seams/0001.sql"],
            "docker/migrations/skip-manifest.yaml",
        ),
        (
            "omnimarket",
            ["src/omnimarket/nodes/node_x/migrations/0002.sql"],
            "src/omnimarket/nodes/node_x/migrations/0001.sql",
        ),
    ],
)
def test_added_changed_and_renamed_schema_files_of_each_source_are_counted(
    tmp_path: Path, clone: str, added: list[str], modified: str
) -> None:
    git = _repository(tmp_path / clone)
    folder = added[0].rpartition("/")[0]
    renamed, origin = f"{folder}/9000_renamed.sql", f"{folder}/9000_origin.sql"
    first = git.commit(
        {modified: "select 1;\n" * 3, origin: "select 'kept';\n" * 9, "README": "a"}
    )
    changed = git.commit({modified: "select 2;\n" * 3})
    new = git.commit(dict.fromkeys(added, "select 3;\n"))
    git.run("mv", origin, renamed)
    moved = git.commit({})
    gate = HandlerSchemaBackupGate(
        ctx=LabRolloutContext(Settings(), load_lab_rollout_keys(), GitRunner()),
        registry_root=tmp_path,
    )
    source = next(
        s for s in gate.declared_settings().schema_sources if s.clone_name == clone
    )

    assert gate._changed(source, first, changed) == [modified]
    assert gate._changed(source, changed, new) == sorted(added)
    assert gate._changed(source, new, moved) == [renamed]


# ---------------------------------------------------------------------------
# One held row per cause and day, and a failed write is retried
# ---------------------------------------------------------------------------


def test_the_row_is_written_once_without_a_stored_alarm() -> None:
    rig = _rig(Lab(NEW_STEPS))
    handler = HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY)

    _run(rig, handler=handler)
    _run(rig, T0 + timedelta(hours=2), handler)

    _held(rig)


def test_a_new_cause_or_a_new_day_writes_a_new_row() -> None:
    lab = Lab(NEW_STEPS)
    lab.declared = {}
    rig = _rig(lab)
    handler = HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY)

    _run(rig, handler=handler)
    _run(rig, T0 + timedelta(days=1), handler)
    assert len(rig.status.rows) == 2

    lab.declaration_refused = True
    _run(rig, T0 + timedelta(days=1, hours=1), handler)
    assert len(rig.status.rows) == 3


class FlakyStatus(FakeStatus):
    down = True

    def write(self, row: Any) -> None:
        if self.down:
            raise OSError("ledger down")
        super().write(row)


def test_a_row_that_could_not_be_written_fails_the_run_and_is_written_later() -> None:
    status = FlakyStatus()
    rig = _rig(Lab(NEW_STEPS), status=status)
    handler = HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY)

    first = _run(rig, handler=handler)
    status.down = False
    _run(rig, T0 + timedelta(hours=2), handler)

    assert first.outcome == "failed"
    assert "the STATUS row was not written: OSError" in first.detail
    assert len(status.rows) == 1


class BrokenAlarm:
    def read(self) -> None:
        raise OSError("unreadable")

    def write(self, alarm: Any) -> None:
        raise OSError("read-only")


def test_an_alarm_store_that_fails_still_holds_and_writes_the_row() -> None:
    rig = _rig(Lab(NEW_STEPS), backup_alarm=BrokenAlarm())

    event = _run(rig)

    assert event.outcome == "completed"
    _held(rig)


class BrokenGate:
    def handle(self, request: ModelSchemaBackupRequest) -> Any:
        raise RuntimeError("broken")


def test_a_check_that_cannot_run_holds_and_fails_the_run() -> None:
    rig = _rig(Lab())
    rig = Rig(
        ports=replace(rig.ports, backup_gate=BrokenGate()),
        applier=rig.applier,
        status=rig.status,
    )

    event = _run(rig)

    assert event.outcome == "failed"
    assert "the backup check could not run (RuntimeError)" in _held(rig)


def test_a_declared_name_cannot_add_a_field_to_the_row() -> None:
    lab = Lab(NEW_STEPS)
    lab.declared = {"tier|database": DECLARED["tier-database"]}
    rig = _rig(lab)

    _run(rig)

    assert "tier/database" in _held(rig)


# ---------------------------------------------------------------------------
# The production composition and the host tick
# ---------------------------------------------------------------------------


def _production_store(**extra: str) -> Any:
    keys = load_lab_rollout_keys()
    kubeconfig = base64.b64encode(b"fixture").decode()
    names = {
        "registry_url": "https://registry.example.invalid",
        "registry_repository": "lab/runtime",
        "read_kubeconfig": kubeconfig,
        "deploy_kubeconfig": kubeconfig,
        "apply_command": "apply",
        "check_command": "check",
        "status_command": "status",
        "namespace": "ns-under-test",
        **IMAGES,
        **extra,
    }
    values = {keys[name]: value for name, value in names.items()}

    class Store:
        def read(self, key_name: str) -> str | None:
            return values.get(key_name)

    return Store()


def test_the_stored_alarm_keeps_a_fresh_process_from_writing_the_row_again(
    tmp_path: Path,
) -> None:
    keeper = FilePinAlarm(tmp_path / "backup-wait-alarm.json")
    runner = ClusterRunner()

    for hour in (0, 2):
        create_handler(
            reader=_production_store(), runner=runner, backup_alarm=keeper
        ).handle(tick(T0 + timedelta(hours=hour)))

    assert runner.statuses == 1


def test_the_production_composition_compares_in_the_registry_clones(
    tmp_path: Path,
) -> None:
    runner = ClusterRunner(labelled=True)

    create_handler(
        reader=_production_store(), runner=runner, registry_root=tmp_path
    ).handle(tick(T0))

    assert len(runner.applied) == 1


def test_the_host_tick_keeps_the_alarm_in_its_own_file_and_hides_store_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    class StopError(Exception):
        pass

    def capture(**kwargs: object) -> None:
        seen.update(kwargs)
        raise StopError

    monkeypatch.setattr(runtime_lab_rollout_tick, "create_handler", capture)
    key = load_lab_rollout_keys()["read_kubeconfig"]

    with pytest.raises(StopError):
        runtime_lab_rollout_tick.run_once(
            environ={"PATH": "/usr/bin", key: "fixture"},
            now=T0,
            state_dir=tmp_path,
            command_timeout_s=5,
        )

    assert seen["backup_alarm"]._path == tmp_path / "backup-wait-alarm.json"
    assert key not in seen["runner"]._base_env
    assert key not in seen["alarm_send"]._environ


def test_the_gate_takes_the_day_from_the_declared_zone_not_the_askers() -> None:
    lab = _backed_up(Lab(NEW_STEPS))
    request = ModelSchemaBackupRequest(
        namespace="ns-under-test",
        from_tag=OLD_TAG,
        to_tag=NEW_TAG,
        at=datetime.fromisoformat("2026-12-22T22:00:00-05:00"),
    )

    assert _gate(lab).handle(request).missing == ()


def test_a_held_backup_does_not_use_up_the_days_one_start(tmp_path: Path) -> None:
    held = ClusterRunner()
    create_handler(reader=_production_store(), runner=held, records=tmp_path).handle(
        tick(T0)
    )
    assert held.applied == []
    assert not (tmp_path / ROLL_DAY_FILE).exists()
