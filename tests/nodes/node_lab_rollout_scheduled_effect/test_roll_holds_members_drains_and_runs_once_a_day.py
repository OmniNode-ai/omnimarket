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
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_apply,
    runtime_lab_rollout_tick,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutContext,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_roll_gate import (
    MEMBER_HOLDS_FILE,
    PAUSE_FILE,
    ROLL_DAY_FILE,
    DelegationRunReader,
    FileMemberHolds,
    FileRollDay,
    FileRollPause,
    HandlerLabRollGate,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelLabRollDay,
)

from .test_golden_chain_lab_rollout_scheduled import tick
from .test_merged_not_running_omn28116 import T0, Reader, Runner, _git, _store
from .test_roll_hold_omn27589 import OVERLAY, _rig, repo

__all__ = ["repo"]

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
        self.writer_replicas = 1
        self.writer_containers: list[dict[str, str]] | None = None
        self.writer_sidecars: dict[str, str] = {}
        self.apply_skips: set[str] = set()
        self.lacks_new_tag = "no-repository"
        self.status_fails = False
        self.apply_stderr = ""
        self.reads: list[tuple[str, ...]] = []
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
        replicas = 1
        containers = [{"name": container, "image": f"{image}:{tag}"}]
        if name == WRITER:
            replicas = self.writer_replicas
            containers = self.writer_containers or containers
        pod: dict[str, object] = {"containers": containers}
        if name == WRITER and self.writer_sidecars:
            pod["initContainers"] = [
                {"name": sidecar, "restartPolicy": "Always", "image": reference}
                for sidecar, reference in self.writer_sidecars.items()
            ]
        return {
            "kind": "Deployment",
            "metadata": {"name": name},
            "spec": {
                "replicas": replicas,
                "template": {"spec": pod},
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
        err = ""
        code = 0
        self.reads.append(argv)
        if argv[0] == "curl" and "/manifests/" in argv[-1]:
            # Every tag has one set of layers, so no roll here brings a new schema step (AC91 has its own file).
            repository = argv[-1].rpartition("/manifests/")[0]
            layers = [{"digest": repository}]
            out = json.dumps({"config": {"digest": "sha256:c"}, "layers": layers})
        elif argv[0] == "curl" and "/blobs/" in argv[-1]:
            out = json.dumps({"config": {"Labels": {}}})
        elif argv[0] == "curl":
            lacking = self.lacks_new_tag in argv[-1]
            out = json.dumps(
                {"tags": [t for t in self.tags if t != NEW or not lacking]}
            )
        elif argv[0] == "apply-lab" and self.apply_stderr:
            code, err = 3, self.apply_stderr
        elif argv[0] == "apply-lab":
            self.changes.append(argv)
            tag = argv[argv.index("--runtime-image") + 1].rpartition(":")[2]
            kept = {
                argv[i + 1].replace("dev-bus-", "omninode-runtime-dev-bus-")
                for i, a in enumerate(argv)
                if a == "--leave-out"
            }
            for name, (image, _) in self.images.items():
                if image == RUNTIME and name not in kept | self.apply_skips:
                    self.images[name] = (image, tag)
        elif argv[0] == "check-lab":
            out = json.dumps({"signin_ok": True, "answer_ok": True, "detail": ""})
        elif argv[0] == "status-lab" and self.status_fails:
            code = 1
        elif argv[0] == "status-lab":
            self.rows.append(json.loads(stdin or "{}"))
        elif "logs" in argv:
            out = self.log
        elif "set" in argv:
            self.changes.append(argv)
            at = argv.index("image") + 1
            name = argv[at].partition("/")[2]
            for pair in argv[at + 1 :]:
                container, _, reference = pair.partition("=")
                if name == WRITER and container in self.writer_sidecars:
                    self.writer_sidecars[container] = reference
                    continue
                image, _, tag = reference.rpartition(":")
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
        return ModelCommandResult(returncode=code, stdout=out, stderr=err)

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
    assert [r["verdict"] for r in cluster.rows] == [EnumRolloutVerdict.FAILED]


def test_a_held_record_writer_stays(tmp_path: Path) -> None:
    cluster = Cluster()
    hold(tmp_path, WRITER, NOW + timedelta(hours=2))

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.tag_of(MAIN) == NEW
    assert cluster.tag_of(WRITER) == OLD
    assert "--leave-out" not in cluster.changes[0]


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
    assert any("--since=1800s" in argv for argv in cluster.reads)
    assert any(
        argv[-3:] == ("rollout", "status", f"deployment/{WRITER}")
        for argv in cluster.reads
    )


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

    assert key == f"LAB_ROLLOUT_{logical.upper()}"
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
    assert EnumRolloutVerdict.FAILED in [r["verdict"] for r in cluster.rows]


@pytest.mark.parametrize("window", ["05:00-05:00", "05:00"])
def test_a_window_that_is_not_a_window_applies_nothing(
    tmp_path: Path, window: str
) -> None:
    cluster = Cluster()
    cluster.store[load_lab_rollout_keys()["roll_window"]] = window

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "roll window could not be read" in detail
    assert cluster.changes == []


def test_the_window_end_is_outside_and_the_reason_is_one_line(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.store[load_lab_rollout_keys()["roll_window"]] = "05:00-\n09:00"

    _, detail = run_tick(cluster, tmp_path, NOW.replace(hour=9))

    assert "outside the roll window 05:00- 09:00 UTC" in detail
    assert cluster.changes == []


def test_a_window_across_midnight_is_one_day(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.store[load_lab_rollout_keys()["roll_window"]] = "23:00-02:00"

    run_tick(cluster, tmp_path, NOW.replace(hour=23, minute=30))
    assert cluster.tag_of(MAIN) == NEW

    cluster.tags.append(NEWER)
    _, detail = run_tick(
        cluster, tmp_path, NOW.replace(hour=0, minute=30) + timedelta(days=1)
    )

    assert "already started" in detail
    assert cluster.tag_of(MAIN) == NEW


def test_a_removed_hold_file_holds_no_name_any_more(tmp_path: Path) -> None:
    hold(tmp_path, HELD, NOW + timedelta(hours=2))
    holds = FileMemberHolds(tmp_path / MEMBER_HOLDS_FILE)
    holds.load(NOW)
    (tmp_path / MEMBER_HOLDS_FILE).unlink()

    assert holds.load(NOW) == ()
    assert holds.names == frozenset()


def test_the_day_record_makes_its_own_folder(tmp_path: Path) -> None:
    record = FileRollDay(tmp_path / "records" / ROLL_DAY_FILE)

    record.write(ModelLabRollDay(day=NOW.date(), started_at=NOW))

    assert record.read() == ModelLabRollDay(day=NOW.date(), started_at=NOW)


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (MEMBER_HOLDS_FILE, "member hold record could not be read"),
        (ROLL_DAY_FILE, "record of the day's start could not be read"),
    ],
)
def test_a_record_that_does_not_load_applies_nothing_and_writes_a_row(
    tmp_path: Path, record: str, reason: str
) -> None:
    cluster = Cluster()
    (tmp_path / record).write_text("not json")

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert reason in detail
    assert cluster.changes == []
    assert [r["verdict"] for r in cluster.rows] == [EnumRolloutVerdict.FAILED]


def test_a_day_that_cannot_be_recorded_applies_nothing(tmp_path: Path) -> None:
    cluster = Cluster()
    (tmp_path / f"{ROLL_DAY_FILE}.tmp").mkdir()

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "day's start could not be recorded" in detail
    assert cluster.changes == []


def test_a_roll_refused_before_it_applies_gives_the_day_back(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.lacks_new_tag = "/onex-api/"

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "refused before it applied" in detail
    assert cluster.changes == []
    assert not (tmp_path / ROLL_DAY_FILE).exists()


def test_an_apply_refused_before_its_first_change_gives_the_day_back(
    tmp_path: Path,
) -> None:
    cluster = Cluster()
    cluster.apply_stderr = "error: the tree changed BEFORE the rebuild\n"

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "refused before it applied" in detail
    assert cluster.changes == []
    assert not (tmp_path / ROLL_DAY_FILE).exists()


@pytest.mark.parametrize("path", ["holds", "gate", "writer"])
def test_a_failure_whose_row_cannot_be_written_says_so(
    tmp_path: Path, path: str
) -> None:
    cluster = Cluster()
    cluster.status_fails = True
    if path == "holds":
        (tmp_path / MEMBER_HOLDS_FILE).write_text("not json")
    elif path == "gate":
        hold(tmp_path, "onex-api", NOW + timedelta(hours=2))
    else:
        cluster.writer_fails = True

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "STATUS row" in detail


def test_a_held_delegation_member_is_not_waited_for(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.log = OPEN_RUN
    hold(tmp_path, DELEGATION, NOW + timedelta(hours=2))

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.tag_of(MAIN) == NEW
    assert cluster.tag_of(DELEGATION) == OLD


def test_a_namespace_without_the_delegation_member_has_nothing_to_drain(
    tmp_path: Path,
) -> None:
    cluster = Cluster()
    cluster.log = OPEN_RUN
    del cluster.images[DELEGATION]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.tag_of(MAIN) == NEW


def test_a_record_writer_on_the_runtime_image_still_moves_last(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.images[WRITER] = (RUNTIME, OLD)
    cluster.apply_skips = {WRITER}

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert "moved alone" in detail
    assert cluster.tag_of(WRITER) == NEW


@pytest.mark.parametrize("state", ["stopped", "absent", "already-moved"])
def test_a_record_writer_with_nothing_to_move_is_left_alone(
    tmp_path: Path, state: str
) -> None:
    cluster = Cluster()
    if state == "stopped":
        cluster.writer_replicas = 0
    elif state == "absent":
        del cluster.images[WRITER]
    else:
        cluster.images[WRITER] = (FACTORY, NEW)

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert [c[0] for c in cluster.changes] == ["apply-lab"]
    assert "record writer" not in detail


def test_only_the_declared_container_of_the_record_writer_moves(
    tmp_path: Path,
) -> None:
    cluster = Cluster()
    cluster.writer_containers = [
        {"name": "sidecar", "image": f"registry.example/lab/sidecar:{OLD}"},
        {"name": "work-ledger-serve", "image": f"{FACTORY}:{OLD}"},
    ]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.images[WRITER] == (FACTORY, NEW)


@pytest.mark.parametrize("start", ["both-behind", "comes-back", "sidecar-behind"])
def test_the_record_writers_sidecar_moves_with_it(tmp_path: Path, start: str) -> None:
    """The writer as the lab runs it: one container and one init sidecar on one image, moved by one call."""
    cluster = Cluster()
    other = f"registry.example/lab/other:{OLD}"
    cluster.writer_sidecars = {
        "hook-emit-drainer": f"{FACTORY}:{OLD}",
        "other-init": other,
    }
    cluster.writer_fails = start == "comes-back"
    if start == "sidecar-behind":
        cluster.images[WRITER] = (FACTORY, NEW)
        cluster.writer_fails = False

    outcome, detail = run_tick(cluster, tmp_path)

    ends_on = OLD if start == "comes-back" else NEW
    assert outcome == ("failed" if start == "comes-back" else "completed"), detail
    assert cluster.tag_of(WRITER) == ends_on
    assert cluster.writer_sidecars == {
        "hook-emit-drainer": f"{FACTORY}:{ends_on}",
        "other-init": other,
    }
    moves = [c for c in cluster.changes if f"deployment/{WRITER}" in c]
    named = [
        sorted(pair.partition("=")[0] for pair in c[c.index("image") + 2 :])
        for c in moves
    ]
    expected = {
        "both-behind": [["hook-emit-drainer", "work-ledger-serve"]],
        "comes-back": [["hook-emit-drainer", "work-ledger-serve"]] * 2,
        "sidecar-behind": [["hook-emit-drainer"]],
    }
    assert named == expected[start]
    waited = [
        argv
        for argv in cluster.reads
        if argv[-3:] == ("rollout", "status", f"deployment/{WRITER}")
    ]
    assert len(waited) == len(moves)
    assert (f"is back on {OLD}:" in detail) == (start == "comes-back")


class _FailedCheck(Cluster):
    """The roll applies, then its check says no or does not run."""

    def __init__(self, returncode: int) -> None:
        super().__init__()
        self.check_returncode = returncode

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        if argv[0] != "check-lab":
            return super().run(argv, env=env, stdin=stdin)
        self.reads.append(argv)
        answer = {"signin_ok": False, "answer_ok": True, "detail": "x"}
        return ModelCommandResult(
            returncode=self.check_returncode, stdout=json.dumps(answer), stderr=""
        )


class _FailedApply(Cluster):
    """The apply of the new build fails after it started; the apply of the old one works."""

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        if argv[0] != "apply-lab" or NEW not in " ".join(argv):
            return super().run(argv, env=env, stdin=stdin)
        self.reads.append(argv)
        self.changes.append(argv)
        return ModelCommandResult(
            returncode=1, stdout="", stderr="error: a member did not become ready\n"
        )


def _the_day_is_kept(cluster: Cluster, state: Path) -> None:
    run_tick(cluster, state)
    assert (state / ROLL_DAY_FILE).exists()
    assert any(argv[0] == "apply-lab" for argv in cluster.changes)
    before = len(cluster.changes)
    cluster.tags.append(NEWER)

    _, detail = run_tick(cluster, state, NOW + timedelta(hours=2))

    assert "already started" in detail
    assert len(cluster.changes) == before


@pytest.mark.parametrize("returncode", [0, 1], ids=["says-no", "does-not-run"])
def test_a_roll_rolled_back_after_its_check_keeps_the_day(
    tmp_path: Path, returncode: int
) -> None:
    _the_day_is_kept(_FailedCheck(returncode), tmp_path)


def test_a_roll_rolled_back_after_its_apply_keeps_the_day(tmp_path: Path) -> None:
    _the_day_is_kept(_FailedApply(), tmp_path)


@pytest.mark.parametrize(
    "container",
    [
        {"name": "work-ledger-serve", "image": FACTORY},
        {"name": "sidecar", "image": f"{FACTORY}:{OLD}"},
    ],
    ids=["untagged", "not-there"],
)
def test_a_record_writer_without_its_tagged_container_fails_the_run(
    tmp_path: Path, container: dict[str, str]
) -> None:
    cluster = Cluster()
    cluster.writer_containers = [container]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "has no tagged container" in detail
    assert [c[0] for c in cluster.changes] == ["apply-lab"]


def test_a_record_writer_whose_repository_lacks_the_build_stays(
    tmp_path: Path,
) -> None:
    cluster = Cluster()
    cluster.lacks_new_tag = "/omninode-factory/"

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "did not move" in detail
    assert cluster.tag_of(WRITER) == OLD


def test_the_host_tick_gives_the_handler_its_record_folder(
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
            now=NOW,
            state_dir=tmp_path,
            command_timeout_s=5,
        )

    assert seen["records"] == tmp_path


def test_an_overlay_archive_that_fails_runs_no_apply_script(tmp_path: Path) -> None:
    ran: list[str] = []

    def run(argv: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> int:
        ran.append(argv[0])
        return 1

    code = runtime_lab_rollout_apply.apply(
        overlay_clone=tmp_path,
        ref="no-such-ref",
        script="k8s/lab/apply.sh",
        namespace=NAMESPACE,
        image_args=(),
        environ={},
        scratch_root=tmp_path,
        run=run,
    )

    assert code == runtime_lab_rollout_apply.EXIT_ARCHIVE_FAILED
    assert ran == ["git"]


def test_a_waiting_reason_is_on_the_merged_not_running_row(
    repo: tuple[Path, str, str, str], tmp_path: Path
) -> None:
    clone, running, carried, _ = repo
    rig = _rig(clone, running, carried, tmp_path / "no-roll-hold.json")
    holds = FileMemberHolds(tmp_path / MEMBER_HOLDS_FILE)
    day = FileRollDay(tmp_path / ROLL_DAY_FILE)
    gate = HandlerLabRollGate(
        window=lambda: "00:00-00:01",
        day=day,
        runs=DelegationRunReader(
            LabRolloutContext(Reader(_store()), load_lab_rollout_keys(), Runner({}, {}))
        ),
        member_prefix="member-",
        record_writer=WRITER,
        drain_deployments=(),
    )
    scheduled = SimpleNamespace(
        holds=holds,
        day=day,
        gate=gate,
        writer=None,
        pause=FileRollPause(None, tmp_path / PAUSE_FILE),
    )
    ports = replace(rig.ports, scheduled=scheduled)

    HandlerLabRolloutScheduled(ports=ports, settings=OVERLAY).handle(tick(T0))

    (lag,) = [row for row in rig.status.rows if "lacks" in row.detail]
    assert lag.detail.endswith("; outside the roll window 00:00-00:01 UTC")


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
