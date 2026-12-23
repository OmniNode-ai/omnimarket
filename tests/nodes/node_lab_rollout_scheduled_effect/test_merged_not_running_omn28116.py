# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A merged change to a node a CronJob runs, absent from the CronJob's image past the limit, raises one alarm (OMN-28116).

The image label and tag readers are exercised against a recorded sample of the lab registry, and the history reader
against a real git repository with fixed commit times.
"""

from __future__ import annotations

import base64
import json
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_rollout_keys,
)

pytestmark = pytest.mark.unit

# The runner's git gets an environment of its own: a git hook's GIT_DIR would otherwise override ``git -C``.
GIT_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}

T0 = datetime(2026, 12, 23, 2, 0, tzinfo=UTC)
REG = "registry.example.invalid"
SAMPLE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "recorded_image_labels.json").read_text()
)
LABELLED = "factory:20261222T1915Z-28116-cbc9e010c-6a097da4"
UNKNOWN_LABEL = "runtime:20261218T202539Z-1439b3c6"
NODE_A = "node_alpha_effect"
NODE_B = "node_beta_effect"


def _git(repo: Path, *args: str, at: datetime | None = None) -> str:
    stamp = (
        {}
        if at is None
        else {
            "GIT_AUTHOR_DATE": at.isoformat(),
            "GIT_COMMITTER_DATE": at.isoformat(),
        }
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(GIT_ENV | stamp),
    ).stdout.strip()


def _commit(repo: Path, node: str, subject: str, at: datetime) -> str:
    folder = repo / "src" / "omnimarket" / "nodes" / node
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "handler.py").open("a") as handle:
        handle.write(f"# {subject}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-verify", "-m", subject, at=at)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def history(tmp_path: Path) -> tuple[Path, str, str]:
    """A clone whose origin/dev holds two node A changes after the image commit, the older one 30 hours old."""
    repo = tmp_path / "omnimarket"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, NODE_B, "seed beta", T0 - timedelta(hours=60))
    image_commit = _commit(repo, NODE_A, "seed alpha", T0 - timedelta(hours=50))
    _commit(repo, NODE_A, "fix: alpha | first", T0 - timedelta(hours=30))
    newest = _commit(repo, NODE_A, "fix: alpha second", T0 - timedelta(hours=2))
    _git(repo, "update-ref", "refs/remotes/origin/dev", newest)
    return tmp_path, image_commit, newest


class Runner:
    """Answers the registry and the cluster from fixtures and runs git for real."""

    def __init__(
        self,
        cronjobs: dict[str, dict[str, tuple[str, str]]],
        labels: Mapping[str, str],
    ) -> None:
        self.cronjobs = cronjobs
        self.labels = labels
        self.rows: list[dict[str, Any]] = []

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        exe = argv[0]
        out = ""
        if exe == "git":
            done = subprocess.run(
                list(argv), capture_output=True, text=True, env=GIT_ENV
            )
            return ModelCommandResult(
                returncode=done.returncode, stdout=done.stdout, stderr=done.stderr
            )
        if exe == "curl":
            path = argv[-1].split("/v2/", 1)[1]
            if "/manifests/" in path:
                repository, ref = path.split("/manifests/")
                name = repository.rsplit("/", 1)[-1]
                if ref.startswith("sha256:"):
                    out = json.dumps(
                        {"config": {"digest": f"cfg:{ref.removeprefix('sha256:')}"}}
                    )
                elif f"{name}:{ref}" not in self.labels:
                    return ModelCommandResult(returncode=22, stderr="404")
                else:
                    out = json.dumps(
                        {
                            "manifests": [
                                {
                                    "digest": f"sha256:{name}:{ref}",
                                    "platform": {"os": "linux"},
                                }
                            ]
                        }
                    )
            elif "/blobs/" in path:
                key = path.split("/blobs/cfg:", 1)[1]
                out = json.dumps(
                    {
                        "config": {
                            "Labels": {
                                "com.omninode.omnimarket_vcs_ref": self.labels[key]
                            }
                        }
                    }
                )
            else:
                out = json.dumps({"tags": []})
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
                                            "spec": {
                                                "containers": [
                                                    {
                                                        "image": f"{REG}/lab/{image}",
                                                        "command": ["sh", "-c"],
                                                        "args": [command],
                                                    }
                                                ]
                                            }
                                        }
                                    }
                                }
                            },
                        }
                        for name, (image, command) in self.cronjobs.get(
                            namespace, {}
                        ).items()
                    ]
                }
            )
        elif exe == "kubectl" and "configmap" in argv:
            out = ""
        elif exe == "kubectl":
            out = json.dumps({"items": []})
        elif exe == "lab-status":
            assert stdin is not None
            self.rows.append(json.loads(stdin))
        return ModelCommandResult(returncode=0, stdout=out)


class Reader:
    def __init__(self, store: dict[str, str]) -> None:
        self._store = store

    def read(self, key_name: str) -> str | None:
        return self._store.get(key_name)


def _store(**extra: str) -> dict[str, str]:
    keys = load_lab_rollout_keys()
    values = {
        "registry_url": f"http://{REG}",
        "registry_repository": "lab/runtime",
        "read_kubeconfig": base64.b64encode(b"placeholder").decode(),
        "apply_command": "apply-lab-lane",
        "check_command": "lab-check",
        "status_command": "lab-status",
        "namespace": "fixture-namespace",
        "image_runtime": f"{REG}/lab/runtime",
        "image_api": f"{REG}/lab/api",
        "image_infra_migrate": f"{REG}/lab/infra-migrate",
        "image_cloud_migrate": f"{REG}/lab/cloud-migrate",
        "pin_namespaces": "lab-checks",
        "max_age_hours": "100000",
    }
    store = {keys[name]: value for name, value in values.items()}
    store.update({keys[name]: value for name, value in extra.items()})
    return store


def _run(
    runner: Runner, registry_root: Path, at: tuple[datetime, ...] = (T0,), **extra: str
) -> list[dict[str, Any]]:
    handler = create_handler(
        reader=Reader(_store(**extra)), runner=runner, registry_root=registry_root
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


def _runs(node: str) -> str:
    return f"exec python -m omnimarket.nodes.{node}.runtime_tick --state-dir /s"


def test_merged_not_running_names_the_oldest_change_the_image_lacks_and_its_age(
    history: tuple[Path, str, str],
) -> None:
    registry_root, image_commit, newest = history
    runner = Runner(
        {
            "lab-checks": {
                "behind": ("factory:t1", _runs(NODE_A)),
                "current": ("factory:t2", _runs(NODE_A)),
                "untouched": ("factory:t1", _runs(NODE_B)),
            }
        },
        {"factory:t1": image_commit, "factory:t2": newest},
    )

    (alarm,) = _run(runner, registry_root, at=(T0, T0 + timedelta(minutes=11)))

    detail = alarm["detail"]
    assert "lab-checks/behind" in detail
    assert NODE_A in detail
    assert "merged 30 h ago" in detail
    assert "fix: alpha / first" in detail
    assert "alpha second" not in detail
    assert "current" not in detail
    assert "untouched" not in detail


def test_merged_not_running_age_limit_is_a_setting_the_store_overrides(
    history: tuple[Path, str, str],
) -> None:
    registry_root, image_commit, _ = history
    cronjobs = {"lab-checks": {"behind": ("factory:t1", _runs(NODE_A))}}
    labels = {"factory:t1": image_commit}

    assert (
        _run(Runner(cronjobs, labels), registry_root, merged_max_age_hours="31") == []
    )
    (alarm,) = _run(Runner(cronjobs, labels), registry_root, merged_max_age_hours="29")
    assert "older than 29 h" in alarm["detail"]


def test_merged_not_running_commit_from_the_tag_when_the_label_is_unknown(
    history: tuple[Path, str, str],
) -> None:
    registry_root, image_commit, _ = history
    tag = f"20261218T2025Z-{image_commit[:8]}"
    runner = Runner(
        {"lab-checks": {"tagged": (f"factory:{tag}", _runs(NODE_A))}},
        {f"factory:{tag}": "unknown"},
    )

    (alarm,) = _run(runner, registry_root)

    assert "lab-checks/tagged" in alarm["detail"]
    assert "merged 30 h ago" in alarm["detail"]


def test_merged_not_running_names_every_unreadable_cronjob_as_unread(
    history: tuple[Path, str, str],
) -> None:
    registry_root, image_commit, _ = history
    runner = Runner(
        {
            "lab-checks": {
                "third-party": ("k8s:1.31.4", _runs(NODE_A)),
                "not-in-clone": ("factory:t9", _runs(NODE_A)),
                "no-node": ("factory:t1", "echo done"),
            }
        },
        {"factory:t1": image_commit, "factory:t9": "f" * 40},
    )

    (alarm,) = _run(runner, registry_root)

    detail = alarm["detail"]
    for name in ("third-party", "not-in-clone", "no-node"):
        assert f"lab-checks/{name} unread" in detail


def test_merged_not_running_reads_an_image_pinned_by_digest_alone(
    history: tuple[Path, str, str],
) -> None:
    registry_root, image_commit, _ = history
    runner = Runner(
        {"lab-checks": {"by-digest": ("factory@sha256:abc", _runs(NODE_A))}},
        {"abc": image_commit},
    )

    (alarm,) = _run(runner, registry_root)

    assert "lab-checks/by-digest" in alarm["detail"]
    assert "merged 30 h ago" in alarm["detail"]


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        (LABELLED, "6a097da4258f1b078895838e2de75c0b21aef3d9"),
        (UNKNOWN_LABEL, "1439b3c6"),
    ],
)
def test_merged_not_running_both_commit_parsers_read_the_recorded_sample(
    sample: str, expected: str
) -> None:
    from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_merged_lag import (
        commit_of_labels,
        commit_of_tag,
    )

    labels = SAMPLE[sample]["config"]["config"]["Labels"]
    tag = sample.split(":", 1)[1]
    assert (commit_of_labels(labels) or commit_of_tag(tag)) == expected
    assert commit_of_tag(tag) == tag.rsplit("-", 1)[1]
    assert commit_of_labels({"com.omninode.omnimarket_vcs_ref": "unknown"}) is None
    assert commit_of_tag("20261222T1800Z") is None
    assert commit_of_tag("1.31.4") is None
    assert commit_of_tag("20261216T005118Z-1c069d77-api06b13144") is None
