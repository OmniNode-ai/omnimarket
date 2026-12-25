# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dev runtime on Kubernetes: the build holding a merge is read from the deployment's image tag, never over docker.

The entry is run whole (``read --run-record``) over real git clones and a kubectl stand-in; no ssh target is set, so
any read that still goes to a Docker host is unread.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_merged_change_reading_effect import (
    runtime_merged_change_reading as entry,
)

NODES = Path(entry.__file__).resolve().parents[1]
STAMP = "20261225T031405Z"
HEALTHY = (
    "2026-12-25 03:40:00 [INFO] omnibase_infra.services.service_runtime_health_monitor: "
    "Runtime health check: status=HEALTHY contracts=1 errors=0"
)
PUBLISHED = (
    "2026-12-25 03:41:00 [INFO] omnibase_infra.runtime.service_dispatch_result_applier: "
    "Published output event to onex.evt.omnimarket.schedule-run.v1 (correlation_id=x)"
)


def _git(clone: Path, *args: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-C",
            str(clone),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@invalid",
            *args,
        ],
        capture_output=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.decode().strip()


def _commit(clone: Path, subject: str) -> str:
    _git(clone, "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", subject)
    return _git(clone, "rev-parse", "HEAD")


class _Lab:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.shas: dict[str, tuple[str, str]] = {}
        for repo in ("omnimarket", "omnibase_infra"):
            clone = root / "home" / repo
            clone.mkdir(parents=True)
            _git(clone, "init", "-q")
            built = _commit(clone, f"{repo} built (#1)")
            later = _commit(clone, f"{repo} merged after the build (#2)")
            self.shas[repo] = (built, later)
        declared = root / "declared"
        dev = yaml.safe_load(
            (NODES / "node_dev_deploy_reading_effect/overlay.example.yaml").read_text()
        )
        self.kubectl = root / "kubectl"
        dev["deploy_agent"]["kubectl_command"] = ["sh", str(self.kubectl)]
        self._write(declared / "node_dev_deploy_reading_effect", dev)
        self._write(
            declared / "runtime_host_reads",
            {
                "ssh_host_env": "TEST_UNSET_RUNTIME_SSH",
                "compose_project": "proj",
                "fleet_service": "svc",
                "provenance_service": "svc",
                "provenance_path": "/app/p.json",
                "repo_refs": [
                    {"repo": r, "clone_relpath": r, "ref_path": ["a"]}
                    for r in ("omnimarket", "omnibase_infra")
                ],
            },
        )
        self._write(declared / "merged_change_runners", {"runners": []})
        for name in (
            "MERGED_CHANGE_RUNNERS_OVERLAY_PATH",
            "RUNTIME_HOST_READS_OVERLAY_PATH",
            "TEST_UNSET_RUNTIME_SSH",
        ):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(declared))
        monkeypatch.setenv("OMNI_HOME", str(root / "home"))

    @staticmethod
    def _write(directory: Path, document: object) -> None:
        directory.mkdir(parents=True)
        (directory / "overlay.yaml").write_text(yaml.safe_dump(document))

    def deploy(self, tag: str, *log: str, pods_exit: int = 0) -> None:
        pods = {
            "items": [
                {
                    "metadata": {
                        "name": "omninode-runtime-abc-1",
                        "ownerReferences": [{"name": "omninode-runtime-abc"}],
                    },
                    "status": {"startTime": "2026-12-25T03:35:14Z"},
                    "spec": {"containers": [{"image": f"reg:5000/lab/rt:{tag}"}]},
                }
            ]
        }
        (self.root / "pods.json").write_text(json.dumps(pods))
        (self.root / "log.txt").write_text(
            "\n".join(log or (HEALTHY, PUBLISHED)) + "\n"
        )
        self.kubectl.write_text(
            f'case "$3" in get) cat {self.root}/pods.json; exit {pods_exit};; '
            f"logs) cat {self.root}/log.txt;; *) exit 9;; esac\n"
        )

    def record(self, capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
        args = ["read", "--run-record"]
        for repo, (built, later) in self.shas.items():
            args += ["--change", f"{repo}#1={built}", "--change", f"{repo}#2={later}"]
        assert entry.main(args) == 0
        document: dict[str, object] = json.loads(capsys.readouterr().out)
        return document


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Lab:
    return _Lab(tmp_path, monkeypatch)


def _facts(record: dict[str, object]) -> dict[tuple[str, int], bool]:
    facts = record["build_facts"]
    assert isinstance(facts, list)
    return {(f["repo"], f["number"]): f["in_build"] for f in facts}


@pytest.mark.parametrize("repo", ["omnimarket", "omnibase_infra"])
def test_the_image_tag_commit_answers_in_build_for_the_repository_it_names(
    lab: _Lab, capsys: pytest.CaptureFixture[str], repo: str
) -> None:
    lab.deploy(f"{STAMP}-{lab.shas[repo][0][:8]}")
    record = lab.record(capsys)
    assert _facts(record) == {(repo, 1): True, (repo, 2): False}
    # The other repository is not named by the tag: unread, never "not in the build".
    assert record["build_unread"] == sorted(set(lab.shas) - {repo})
    assert record["published_unread"] is False


def test_a_branch_tag_names_the_omnimarket_commit_after_the_infix(
    lab: _Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    infra, market = lab.shas["omnibase_infra"][0], lab.shas["omnimarket"][1]
    lab.deploy(f"{STAMP}-{infra[:8]}-mkt-{market[:10]}")
    record = lab.record(capsys)
    assert _facts(record) == {("omnimarket", 1): True, ("omnimarket", 2): True}
    assert record["build_unread"] == ["omnibase_infra"]


@pytest.mark.parametrize(
    ("tag", "pods_exit"),
    [("latest", 0), (f"{STAMP}-deadbeef", 0), (f"{STAMP}-deadbeef", 1)],
)
def test_a_tag_that_names_no_known_commit_reads_every_repository_unread(
    lab: _Lab, capsys: pytest.CaptureFixture[str], tag: str, pods_exit: int
) -> None:
    lab.deploy(tag, pods_exit=pods_exit)
    record = lab.record(capsys)
    assert record["build_facts"] == []
    assert record["build_unread"] == ["omnibase_infra", "omnimarket"]


def test_a_pod_log_with_no_publish_line_is_published_unread(
    lab: _Lab, capsys: pytest.CaptureFixture[str]
) -> None:
    """One pod's log with no publish line cannot say a node never ran."""
    lab.deploy(f"{STAMP}-{lab.shas['omnimarket'][0][:8]}", HEALTHY)
    record = lab.record(capsys)
    assert record["published_unread"] is True
    assert _facts(record)[("omnimarket", 1)] is True
