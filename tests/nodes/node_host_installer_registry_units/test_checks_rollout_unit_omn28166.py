# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the lab-checks rollout unit (OMN-28166).

The unit applies the tracked lab-checks manifests with the lab-checks deploy login: a CronJob the cluster lacks is
created on the images its siblings run, and every object that could not be applied is named. The tests run the module
the unit declares, through its command line, against a fake cluster.
"""

from __future__ import annotations

import base64
import importlib
import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelCommandResult,
)

pytestmark = pytest.mark.unit

UNIT = "lab-checks-rollout"
KUBECONFIG_KEY = "LAB_CHECKS_K3S_DEPLOY_KUBECONFIG_B64"
ALIASES = [{"ip": "192.0.2.1", "hostnames": ["broker.invalid"]}]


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
    module = importlib.import_module(unit["module"])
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
    module = importlib.import_module(unit["module"])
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
