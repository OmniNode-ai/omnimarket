# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the lab-checks rollout unit (OMN-28166).

The unit applies the tracked lab-checks manifests with the lab-checks deploy login: a CronJob the cluster lacks is
created on the images its siblings run, and every object that could not be applied is named. The tests run the module
the unit declares, through its command line, against a fake cluster.
"""

from __future__ import annotations

import base64
import json
import runpy
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from importlib import import_module, resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic import BaseModel, ValidationError

from omnimarket.handlers.operating_limits import read_limits
from omnimarket.models.model_operating_limits import ModelLabChecksRolloutLimits
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_checks_rollout import (
    ModelLabChecksNotApplied,
    ModelLabChecksRolloutReceipt,
    ModelLabChecksRolloutRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.helpers.operating_limits import LimitsStore
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

UNIT = "lab-checks-rollout"
KUBECONFIG_KEY = "LAB_CHECKS_K3S_DEPLOY_KUBECONFIG_B64"
ALIASES = [{"ip": "192.0.2.1", "hostnames": ["broker.invalid"]}]
LIMITS_RECORD = "lab_checks_rollout_limits"
# The test's own stored value; the live one is only in the settings store.
RUN_SECONDS = 480


@pytest.fixture(autouse=True)
def stored_run_limit(operating_limits_store: LimitsStore) -> LimitsStore:
    operating_limits_store.records[LIMITS_RECORD] = {"run_seconds": RUN_SECONDS}
    return operating_limits_store


def _cronjob(
    name: str, image: str, *, aliases: bool = False, suspend: bool | None = None
) -> dict[str, Any]:
    pod: dict[str, Any] = {"containers": [{"name": "check", "image": image}]}
    if aliases:
        pod["hostAliases"] = ALIASES
    spec: dict[str, Any] = {
        "schedule": "0 * * * *",
        "jobTemplate": {"spec": {"template": {"spec": pod}}},
    }
    if suspend is not None:
        spec["suspend"] = suspend
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": name, "namespace": "lab-checks"},
        "spec": spec,
    }


RENDER = [
    {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "lab-checks"}},
    {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": "state", "namespace": "lab-checks"},
    },
    _cronjob("alarm", "omninode-runtime"),
    _cronjob("reading", "omninode-factory"),
    _cronjob("brand-new", "omninode-factory"),
]
LIVE = [
    _cronjob("alarm", "reg.invalid/omninode-runtime:r2", aliases=True),
    _cronjob("reading", "reg.invalid/omninode-factory:f7", aliases=True, suspend=True),
]


class FakeCluster:
    """git, tar and kubectl as the unit's module calls them; applies are recorded."""

    def __init__(
        self,
        *,
        live: list[dict[str, Any]],
        refused: tuple[str, ...] = (),
        timed_out: tuple[str, ...] = (),
        render: list[dict[str, Any]] | None = None,
    ) -> None:
        self.live = live
        self.refused = refused
        self.timed_out = timed_out
        self.render = RENDER if render is None else render
        self.applied: dict[str, dict[str, Any]] = {}
        self.kubeconfigs: list[str] = []
        self.calls: list[tuple[str, ...]] = []

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        self.calls.append(argv)
        if argv[:2] == ("kubectl", "kustomize"):
            return ModelCommandResult(
                returncode=0, stdout=yaml.safe_dump_all(self.render)
            )
        if argv[0] == "kubectl":
            self.kubeconfigs.append(Path(env["KUBECONFIG"]).read_text())
        if argv[:3] == ("kubectl", "get", "cronjobs"):
            if "cronjobs" in self.timed_out:
                raise subprocess.TimeoutExpired(cmd=list(argv), timeout=300)
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"items": self.live})
            )
        if argv[:2] == ("kubectl", "apply"):
            assert stdin is not None
            doc = yaml.safe_load(stdin)
            name = doc["metadata"]["name"]
            if name in self.timed_out:
                raise subprocess.TimeoutExpired(cmd=list(argv), timeout=300)
            if name in self.refused:
                return ModelCommandResult(returncode=1, stderr="error: forbidden")
            self.applied[name] = doc
        return ModelCommandResult(returncode=0)


def _run(
    tmp_path: Path, cluster: FakeCluster, **extra: str
) -> tuple[int, dict[str, Any]]:
    unit = load_units()[UNIT]
    environ = {
        KUBECONFIG_KEY: base64.b64encode(b"checks-deploy-login").decode(),
        "LAB_ROLLOUT_APPLY_COMMAND": (
            "python -m x.apply --overlay-clone /clone --ref origin/main --script o/apply.sh"
        ),
        **extra,
    }
    module = import_module(unit["module"])
    code = module.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")],
        environ=environ,
        runner=cluster,
    )
    return code, json.loads((tmp_path / "state" / "last-run.json").read_text())


def _container_image(doc: dict[str, Any]) -> str:
    return str(
        doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["image"]
    )


def test_the_unit_is_declared_and_reads_the_checks_deploy_login_from_the_store() -> (
    None
):
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["kind"] == "registry_module_tick"
    assert unit["store_environment"]["names"][KUBECONFIG_KEY] == KUBECONFIG_KEY
    root = Path(__file__).resolve().parents[3] / "src"
    assert (root.parent / unit["entry_file"]).is_file()


def test_the_unit_is_started_with_every_setting_its_module_declares() -> None:
    unit = load_units()[UNIT]
    module = import_module(unit["module"])
    names = unit["store_environment"]["names"]
    for key in module._declared()["settings_store"].values():
        assert names.get(key) == key, key


def test_a_cronjob_the_cluster_lacks_is_created_on_the_running_images(
    tmp_path: Path,
) -> None:
    cluster = FakeCluster(live=LIVE)
    code, record = _run(tmp_path, cluster)
    assert code == 0, record
    assert set(cluster.applied) == {"state", "alarm", "reading", "brand-new"}
    new = cluster.applied["brand-new"]
    assert _container_image(new) == "reg.invalid/omninode-factory:f7"
    assert (
        new["spec"]["jobTemplate"]["spec"]["template"]["spec"]["hostAliases"] == ALIASES
    )
    assert (
        _container_image(cluster.applied["alarm"]) == "reg.invalid/omninode-runtime:r2"
    )
    assert cluster.applied["reading"]["spec"]["suspend"] is True
    assert set(cluster.kubeconfigs) == {"checks-deploy-login"}
    archive = next(c for c in cluster.calls if "archive" in c)
    rendered = next(c for c in cluster.calls if c[:2] == ("kubectl", "kustomize"))
    assert rendered[2].endswith("/o/lab-checks")
    assert archive[:3] == ("git", "-C", "/clone")
    assert "origin/main" in archive


def test_a_refused_cronjob_is_named_and_the_others_are_still_applied(
    tmp_path: Path,
) -> None:
    cluster = FakeCluster(live=LIVE, refused=("reading",))
    code, record = _run(tmp_path, cluster)
    assert code == 1
    assert [item["name"] for item in record["not_applied"]] == ["CronJob/reading"]
    assert "forbidden" in record["not_applied"][0]["reason"]
    assert "brand-new" in cluster.applied


def test_a_new_cronjob_with_no_running_image_is_named_not_applied(
    tmp_path: Path,
) -> None:
    cluster = FakeCluster(live=LIVE[:1])
    code, record = _run(tmp_path, cluster)
    assert code == 1
    assert sorted(item["name"] for item in record["not_applied"]) == [
        "CronJob/brand-new",
        "CronJob/reading",
    ]
    assert "omninode-factory" in record["not_applied"][0]["reason"]
    assert "alarm" in cluster.applied


def _earlier_successful_run(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "last-run.json").write_text('{"exit_code": 0}')


def test_a_timed_out_apply_is_named_and_the_others_are_still_applied(
    tmp_path: Path,
) -> None:
    _earlier_successful_run(tmp_path)
    cluster = FakeCluster(live=LIVE, timed_out=("alarm",))
    code, record = _run(tmp_path, cluster)
    assert code == 1
    assert record["exit_code"] == 1
    assert [item["name"] for item in record["not_applied"]] == ["CronJob/alarm"]
    assert "timed out" in record["not_applied"][0]["reason"]
    assert set(cluster.applied) == {"state", "reading", "brand-new"}


def test_a_timed_out_cluster_read_replaces_the_earlier_successful_run(
    tmp_path: Path,
) -> None:
    _earlier_successful_run(tmp_path)
    cluster = FakeCluster(live=LIVE, timed_out=("cronjobs",))
    code, record = _run(tmp_path, cluster)
    assert code == 3
    assert record["exit_code"] == 3
    assert "timed out" in record["detail"]
    assert cluster.applied == {}


def test_a_new_cronjob_takes_the_image_most_installed_jobs_run_not_the_newest(
    tmp_path: Path,
) -> None:
    names = ("newer", "first", "second")
    render = [_cronjob(n, "omninode-factory") for n in (*names, "brand-new")]
    tags = {"newer": "f8", "first": "f7", "second": "f7"}
    live = [_cronjob(n, f"reg.invalid/omninode-factory:{tags[n]}") for n in names]
    cluster = FakeCluster(live=live, render=render)
    code, record = _run(tmp_path, cluster)
    assert code == 0, record
    images = {n: _container_image(doc) for n, doc in cluster.applied.items()}
    assert images == {
        "newer": "reg.invalid/omninode-factory:f8",
        "first": "reg.invalid/omninode-factory:f7",
        "second": "reg.invalid/omninode-factory:f7",
        "brand-new": "reg.invalid/omninode-factory:f7",
    }


def test_an_unfiled_login_ends_unreadable_and_applies_nothing(tmp_path: Path) -> None:
    cluster = FakeCluster(live=LIVE)
    code, record = _run(tmp_path, cluster, **{KUBECONFIG_KEY: ""})
    assert code == 3
    assert KUBECONFIG_KEY in record["detail"]
    assert cluster.applied == {}


ROLLOUT = "omnimarket.nodes.node_lab_rollout_scheduled_effect"
APPLY = ("kubectl", "apply", "-n", "lab-checks", "-f", "-")


def _contract() -> dict[str, Any]:
    text = resources.files(ROLLOUT).joinpath("contract.yaml").read_text("utf-8")
    contract: dict[str, Any] = yaml.safe_load(text)
    return contract


def _pod(doc: Mapping[str, Any]) -> dict[str, Any]:
    pod: dict[str, Any] = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return pod


def test_the_unit_is_declared_with_every_value_the_installer_renders() -> None:
    unit = dict(load_units()[UNIT])
    override = dict(unit.pop("project_path_override"))
    requires = override.pop("requires")
    assert requires
    assert override == {"request_field": "project_path"}
    assert unit == {
        "platform": "systemd",
        "kind": "registry_module_tick",
        "label": "onex-k8s-lab-checks-rollout",
        "template": "templates/onex-registry-module-tick.service.tmpl",
        "timer_template": "templates/onex-registry-module-tick.timer.tmpl",
        "schedule": {
            "start_interval": 600,
            "run_timeout_s": 540,
            "run_at_load": True,
            "description": "every 600 s and at load",
        },
        "registry_project": "omnimarket",
        "tick_no_sync": True,
        "interpreter_candidates": [
            "/usr/bin/python3.12",
            "/usr/bin/python3.13",
            "/usr/local/bin/python3.13",
        ],
        "module": f"{ROLLOUT}.runtime_lab_checks_rollout",
        "entry_file": (
            "src/omnimarket/nodes/node_lab_rollout_scheduled_effect/runtime_lab_checks_rollout.py"
        ),
        "probe_argv": ["--probe"],
        "store_environment": {
            "reader": (
                "{registry_root}/omnibase_infra/src/omnibase_infra/nodes/"
                "node_setup_local_provision_effect/runtime_host_store_env.py"
            ),
            "interpreter": "/usr/bin/python3",
            "identity_file": ".omnibase/.env",
            "folder": "/shared/env",
            "timeout_s": 10,
            "names": {
                KUBECONFIG_KEY: KUBECONFIG_KEY,
                "LAB_ROLLOUT_APPLY_COMMAND": "LAB_ROLLOUT_APPLY_COMMAND",
            },
        },
        "environment": {"ONEX_WORKSPACE_CONFIG_ROOT": "{workspace_config_root}"},
        "evidence_file": ".local/state/omni/lab-checks-rollout/last-run.json",
        "state_directory": ".onex_state/lab-checks-rollout",
    }


def test_the_node_declares_the_operation_and_its_settings() -> None:
    contract = _contract()
    entry = dict(contract["in_process_handlers"]["lab_checks_rollout"])
    description = entry.pop("description")
    assert description
    models = f"{ROLLOUT}.models.model_lab_checks_rollout"
    assert entry == {
        "operation": "lab_rollout.apply_checks",
        "handler": {
            "module": f"{ROLLOUT}.handlers.handler_lab_checks_rollout",
            "class": "HandlerLabChecksRollout",
        },
        "input_model": f"{models}.ModelLabChecksRolloutRequest",
        "output_model": f"{models}.ModelLabChecksRolloutReceipt",
    }
    handler = import_module(entry["handler"]["module"])
    assert isinstance(getattr(handler, entry["handler"]["class"]), type)
    assert contract["config"]["lab_checks_rollout"] == {
        "namespace": "lab-checks",
        "limits_record": LIMITS_RECORD,
        "settings_store": {
            "deploy_kubeconfig": KUBECONFIG_KEY,
            "apply_command": "LAB_ROLLOUT_APPLY_COMMAND",
        },
    }


def test_the_run_calls_exactly_these_commands_in_this_order(tmp_path: Path) -> None:
    """The claim is applied before the jobs that mount it; every cluster call names the one namespace."""
    before = datetime.now(UTC)
    cluster = FakeCluster(live=LIVE)
    code, record = _run(tmp_path, cluster)
    assert code == 0, record
    folder = str(Path(cluster.calls[1][-1]))
    assert cluster.calls == [
        (
            "git",
            "-C",
            "/clone",
            "archive",
            "--format=tar",
            f"--output={folder}/overlay.tar",
            "origin/main",
        ),
        ("tar", "-x", "-f", f"{folder}/overlay.tar", "-C", folder),
        ("kubectl", "kustomize", f"{folder}/o/lab-checks"),
        ("kubectl", "get", "cronjobs", "-n", "lab-checks", "-o", "json"),
        *[APPLY] * 4,
    ]
    assert list(cluster.applied) == ["state", "alarm", "reading", "brand-new"]
    assert not Path(folder).exists()
    ran_at = datetime.fromisoformat(record.pop("ran_at"))
    assert timedelta(0) <= ran_at - before < timedelta(minutes=5)
    assert record == {
        "applied": [
            "PersistentVolumeClaim/state",
            "CronJob/alarm",
            "CronJob/reading",
            "CronJob/brand-new",
        ],
        "not_applied": [],
        "exit_code": 0,
    }


def test_a_tracked_object_is_applied_as_it_is_tracked(tmp_path: Path) -> None:
    """Only the image, the aliases and the suspend value of a job are taken from the cluster."""
    cluster = FakeCluster(live=LIVE)
    _run(tmp_path, cluster)
    assert cluster.applied["state"] == RENDER[1]
    factory = "reg.invalid/omninode-factory:f7"
    assert cluster.applied["brand-new"] == _cronjob("brand-new", factory, aliases=True)
    assert cluster.applied["reading"] == _cronjob(
        "reading", factory, aliases=True, suspend=True
    )


def test_init_and_added_containers_take_the_running_images(tmp_path: Path) -> None:
    def job(name: str, first: str, check: str, *more: str) -> dict[str, Any]:
        doc = _cronjob(name, check)
        _pod(doc)["initContainers"] = [{"name": "first", "image": first}]
        _pod(doc)["containers"] += [
            {"name": f"more-{i}", "image": image} for i, image in enumerate(more)
        ]
        return doc

    # The installed job lacks the container the manifest added, whose image another container runs.
    render = [
        job("old", "omninode-init", "omninode-factory", "omninode-init"),
        job("brand-new", "omninode-init", "omninode-factory"),
    ]
    cluster = FakeCluster(live=[job("old", "r/init:i1", "r/f:f7")], render=render)
    code, record = _run(tmp_path, cluster)
    assert code == 0, record
    assert cluster.applied == {
        "old": job("old", "r/init:i1", "r/f:f7", "r/init:i1"),
        "brand-new": job("brand-new", "r/init:i1", "r/f:f7"),
    }


def _with_aliases(name: str, image: str, host: str) -> dict[str, Any]:
    doc = _cronjob(name, image)
    if host:
        _pod(doc)["hostAliases"] = [{"ip": "192.0.2.9", "hostnames": [host]}]
    return doc


def test_a_job_keeps_the_manifests_aliases_then_its_own_then_a_siblings(
    tmp_path: Path,
) -> None:
    image = "omninode-factory"
    render = [
        _cronjob("bare", image),
        _cronjob("first", image),
        _cronjob("second", image),
        _with_aliases("tracked", image, "tracked.invalid"),
        _cronjob("brand-new", image),
    ]
    live = [
        _with_aliases("bare", "r/f:1", ""),
        _with_aliases("first", "r/f:1", "first.invalid"),
        _with_aliases("second", "r/f:1", "second.invalid"),
        _with_aliases("tracked", "r/f:1", "old.invalid"),
    ]
    cluster = FakeCluster(live=live, render=render)
    code, record = _run(tmp_path, cluster)
    assert code == 0, record
    assert {
        name: _pod(doc)["hostAliases"][0]["hostnames"][0]
        for name, doc in cluster.applied.items()
    } == {
        "bare": "first.invalid",
        "first": "first.invalid",
        "second": "second.invalid",
        "tracked": "tracked.invalid",
        "brand-new": "first.invalid",
    }


def test_no_alias_is_written_where_no_installed_job_carries_one(tmp_path: Path) -> None:
    render = [_cronjob("alarm", "omninode-runtime")]
    cluster = FakeCluster(live=[_cronjob("alarm", "r/r:1")], render=render)
    _run(tmp_path, cluster)
    assert cluster.applied == {"alarm": _cronjob("alarm", "r/r:1")}


@pytest.mark.parametrize(
    ("tracked", "installed", "expected"),
    [
        (True, False, False),
        (False, True, True),
        (True, None, True),
        (None, None, None),
    ],
)
def test_the_clusters_suspend_value_wins_where_it_has_one(
    tmp_path: Path,
    tracked: bool | None,
    installed: bool | None,
    expected: bool | None,
) -> None:
    render = [_cronjob("alarm", "omninode-runtime", suspend=tracked)]
    live = [_cronjob("alarm", "r/r:1", suspend=installed)]
    cluster = FakeCluster(live=live, render=render)
    _run(tmp_path, cluster)
    assert cluster.applied == {"alarm": _cronjob("alarm", "r/r:1", suspend=expected)}


def test_between_images_as_many_jobs_run_the_greatest_reference_is_taken(
    tmp_path: Path,
) -> None:
    names = ("a", "b", "c")
    render = [_cronjob(n, "omninode-factory") for n in (*names, "brand-new")]
    tags = {"a": "f7", "b": "f9", "c": "f8"}
    live = [_cronjob(n, f"r/f:{tags[n]}") for n in names]
    cluster = FakeCluster(live=live, render=render)
    _run(tmp_path, cluster)
    assert _container_image(cluster.applied["brand-new"]) == "r/f:f9"


def test_only_an_installed_cronjob_tells_the_running_images(tmp_path: Path) -> None:
    """A claim that shares its name with an installed job carries no pod, and an untracked job is not asked."""
    claim = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": "alarm", "namespace": "lab-checks"},
    }
    render = [claim, _cronjob("brand-new", "omninode-factory")]
    live = [_cronjob("alarm", "r/r:1"), _cronjob("untracked", "r/f:1")]
    cluster = FakeCluster(live=live, render=render)
    code, record = _run(tmp_path, cluster)
    assert (code, record["applied"]) == (1, ["PersistentVolumeClaim/alarm"])
    assert record["not_applied"] == [
        {
            "name": "CronJob/brand-new",
            "reason": "no installed CronJob runs an image for omninode-factory",
        }
    ]
    assert cluster.applied == {"alarm": claim}


def test_everything_not_applied_is_named_with_its_reason_and_told(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cluster = FakeCluster(live=LIVE, refused=("state", "reading"))
    code, record = _run(tmp_path, cluster)
    assert code == 1
    refused = "kubectl exited 1: error: forbidden"
    assert record["applied"] == ["CronJob/alarm", "CronJob/brand-new"]
    assert record["not_applied"] == [
        {"name": "PersistentVolumeClaim/state", "reason": refused},
        {"name": "CronJob/reading", "reason": refused},
    ]
    told = capsys.readouterr()
    assert told.err == (
        f"NOT APPLIED PersistentVolumeClaim/state: {refused}\n"
        f"NOT APPLIED CronJob/reading: {refused}\n"
    )
    assert told.out == json.dumps(record) + "\n"


@pytest.mark.parametrize("render", [[], [None, RENDER[1]]])
def test_a_directory_that_renders_no_cronjob_applies_nothing(
    tmp_path: Path, render: list[Any]
) -> None:
    cluster = FakeCluster(live=LIVE, render=render)
    code, record = _run(tmp_path, cluster)
    assert (code, record["exit_code"]) == (3, 3)
    assert record["detail"] == "o/lab-checks renders no CronJob"
    assert cluster.applied == {}


def test_an_empty_document_between_the_manifests_is_passed_over(tmp_path: Path) -> None:
    render: list[Any] = [None, _cronjob("alarm", "omninode-runtime")]
    cluster = FakeCluster(live=LIVE, render=render)
    assert _run(tmp_path, cluster)[0] == 0
    assert list(cluster.applied) == ["alarm"]


@pytest.mark.parametrize("flag", ["--script", "--overlay-clone", "--ref"])
@pytest.mark.parametrize("last", [True, False])
def test_an_apply_command_without_a_flag_ends_unreadable(
    tmp_path: Path, flag: str, last: bool
) -> None:
    values = {"--script": "o/apply.sh", "--overlay-clone": "/clone", "--ref": "r"}
    words = [w for k, v in values.items() if k != flag for w in (k, v)]
    command = " ".join(["x", *words, *([flag] if last else [])])
    cluster = FakeCluster(live=LIVE)
    code, record = _run(tmp_path, cluster, LAB_ROLLOUT_APPLY_COMMAND=command)
    assert code == 3
    assert record["detail"] == f"the apply command names no {flag}"
    assert cluster.calls == []


async def test_the_run_limit_is_a_settable_setting_the_run_reads() -> None:
    handler, _bus, loop = build({})
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": LIMITS_RECORD,
                "key": "document",
                "value": {"run_seconds": 517},
                "actor": ACTOR,
            }
        )
    )
    assert (
        read_limits(LIMITS_RECORD, ModelLabChecksRolloutLimits, loop).run_seconds == 517
    )


class _Clock:
    """Seconds that pass only when a command hangs."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _hanging(
    monkeypatch: pytest.MonkeyPatch, cluster: FakeCluster, takes: float
) -> list[tuple[int, dict[str, str]]]:
    """The module's own command port, each apply of it taking ``takes`` seconds or its bound."""
    module = import_module(f"{ROLLOUT}.runtime_lab_checks_rollout")
    clock = _Clock()
    bounds: list[tuple[int, dict[str, str]]] = []

    class Port:
        def __init__(self, timeout_s: int, base_env: Mapping[str, str]) -> None:
            bounds.append((timeout_s, dict(base_env)))
            self.timeout_s = timeout_s

        def run(
            self,
            argv: tuple[str, ...],
            *,
            env: Mapping[str, str],
            stdin: str | None = None,
        ) -> ModelCommandResult:
            if argv[:2] == ("kubectl", "apply"):
                clock.now += min(takes, self.timeout_s)
                if takes >= self.timeout_s:
                    raise subprocess.TimeoutExpired(list(argv), self.timeout_s)
            return cluster.run(argv, env=env, stdin=stdin)

    monkeypatch.setattr(module, "SubprocessCommandPort", Port)
    monkeypatch.setattr(module, "monotonic", clock)
    return bounds


def _main(tmp_path: Path, *more: str, **extra: str) -> tuple[int, dict[str, Any]]:
    module = import_module(f"{ROLLOUT}.runtime_lab_checks_rollout")
    environ = {
        "KEPT": "yes",
        KUBECONFIG_KEY: base64.b64encode(b"checks-deploy-login").decode(),
        "LAB_ROLLOUT_APPLY_COMMAND": "x --overlay-clone /c --ref r --script o/a.sh",
        **extra,
    }
    state = tmp_path / "not" / "made"
    code = module.main(["--state-dir", str(state), *more], environ=environ)
    # Nothing but the record is left, so a reader never finds a half-written one.
    assert [path.name for path in state.iterdir()] == ["last-run.json"]
    return code, json.loads((state / "last-run.json").read_text())


def test_a_run_whose_applies_hang_ends_before_the_units_bound_and_names_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = FakeCluster(live=LIVE)
    bounds = _hanging(monkeypatch, cluster, takes=10_000)
    code, record = _main(tmp_path)
    assert code == 1
    assert record["applied"] == []
    timed_out = f"Command '{list(APPLY)}' timed out after {{}} seconds"
    spent = "kubectl not started: the run's 480 s are spent"
    assert record["not_applied"] == [
        {"name": "PersistentVolumeClaim/state", "reason": timed_out.format(300)},
        {"name": "CronJob/alarm", "reason": timed_out.format(180)},
        {"name": "CronJob/reading", "reason": spent},
        {"name": "CronJob/brand-new", "reason": spent},
    ]
    # Neither store key reaches a command's environment.
    assert bounds == [(300, {"KEPT": "yes"})] * 5 + [(180, {"KEPT": "yes"})]
    assert load_units()[UNIT]["schedule"]["run_timeout_s"] > RUN_SECONDS


def test_the_last_part_of_a_second_still_starts_a_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = FakeCluster(live=LIVE)
    bounds = _hanging(monkeypatch, cluster, takes=159.9)
    code, record = _main(tmp_path, "--command-timeout-seconds", "200")
    assert [seconds for seconds, _ in bounds] == [200, 200, 200, 200, 200, 200, 161, 1]
    assert code == 1
    assert [item["name"] for item in record["not_applied"]] == ["CronJob/brand-new"]


@pytest.mark.parametrize(
    "stored", [None, {}, {"run_seconds": 0}, {"run_seconds": 480, "other": 1}]
)
def test_a_run_whose_limit_is_unread_applies_nothing_and_records_why(
    tmp_path: Path,
    stored_run_limit: LimitsStore,
    stored: dict[str, object] | None,
) -> None:
    stored_run_limit.records[LIMITS_RECORD] = stored
    cluster = FakeCluster(live=LIVE)
    code, record = _run(tmp_path, cluster)
    assert code == 3
    assert record["detail"].startswith(f"LIMITS_UNREAD: record={LIMITS_RECORD} ")
    assert cluster.calls == []


def test_a_host_that_declares_no_store_reads_the_limit_from_its_lanes_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stored_run_limit: LimitsStore,
) -> None:
    limits_module = "omnimarket.handlers.operating_limits"
    asked: list[bool] = []

    def lane_store(_environ: Mapping[str, str], *, files: bool) -> SimpleNamespace:
        asked.append(files)
        return SimpleNamespace(store=stored_run_limit)

    monkeypatch.setattr(f"{limits_module}._process_store", lambda: None)
    monkeypatch.setattr(f"{limits_module}.resolve_lane_overlay_store", lane_store)
    code, record = _run(tmp_path, FakeCluster(live=LIVE))
    assert code == 0, record
    assert asked == [True]


@pytest.mark.parametrize(
    ("environ", "unset"),
    [
        ({}, f"{KUBECONFIG_KEY},LAB_ROLLOUT_APPLY_COMMAND"),
        ({KUBECONFIG_KEY: "x"}, "LAB_ROLLOUT_APPLY_COMMAND"),
        ({KUBECONFIG_KEY: " ", "LAB_ROLLOUT_APPLY_COMMAND": "x"}, KUBECONFIG_KEY),
        ({KUBECONFIG_KEY: "x", "LAB_ROLLOUT_APPLY_COMMAND": "x"}, "none"),
    ],
)
def test_the_probe_names_the_unset_keys_and_runs_nothing(
    capsys: pytest.CaptureFixture[str], environ: dict[str, str], unset: str
) -> None:
    module = import_module(f"{ROLLOUT}.runtime_lab_checks_rollout")
    cluster = FakeCluster(live=LIVE)
    argv = ["--probe", "--omni-home", "/registry"]
    assert module.main(argv, environ=environ, runner=cluster) == 0
    assert capsys.readouterr().out == f"PROBE unset_keys={unset}\n"
    assert cluster.calls == []


def test_a_run_without_a_state_folder_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = import_module(f"{ROLLOUT}.runtime_lab_checks_rollout")
    cluster = FakeCluster(live=LIVE)
    assert module.main([], environ={}, runner=cluster) == 3
    assert capsys.readouterr().err == "--state-dir is required for a run\n"
    assert cluster.calls == []


def test_the_unit_starts_the_module_on_the_store_readers_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unit = load_units()[UNIT]
    monkeypatch.setenv(KUBECONFIG_KEY, "x")
    monkeypatch.delenv("LAB_ROLLOUT_APPLY_COMMAND", raising=False)
    monkeypatch.setattr(sys, "argv", ["module", *unit["probe_argv"]])
    monkeypatch.delitem(sys.modules, unit["module"], raising=False)
    with pytest.raises(SystemExit) as ended:
        runpy.run_module(unit["module"], run_name="__main__")
    assert ended.value.code == 0
    assert capsys.readouterr().out == "PROBE unset_keys=LAB_ROLLOUT_APPLY_COMMAND\n"


@pytest.mark.parametrize(
    ("model", "least"),
    [
        (
            ModelLabChecksRolloutRequest,
            {"overlay_clone": "c", "ref": "r", "directory": "d", "namespace": "n"},
        ),
        (ModelLabChecksNotApplied, {"name": "n", "reason": "r"}),
        (ModelLabChecksRolloutReceipt, {"applied": ["a"]}),
    ],
)
def test_the_models_take_no_blank_no_unknown_and_no_later_value(
    model: type[BaseModel], least: dict[str, Any]
) -> None:
    made = model.model_validate(least)
    for field, value in least.items():
        with pytest.raises(ValidationError):
            setattr(made, field, value)
        if field not in {"overlay_clone", "applied"}:
            with pytest.raises(ValidationError):
                model.model_validate({**least, field: ""})
    with pytest.raises(ValidationError):
        model.model_validate({**least, "other": 1})
