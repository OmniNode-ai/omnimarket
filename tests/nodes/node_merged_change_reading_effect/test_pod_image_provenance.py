# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The build facts of a Kubernetes dev runtime come from its pod's image tag, never a Docker exec (OMN-25484)."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_merged_change_reading import ModelMcrChange
from omnimarket.nodes.node_merged_change_reading_effect.runtime_merged_change_reading import (
    build_sources,
)

pytestmark = pytest.mark.unit

_PACKAGE = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_NOW = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)


def _git(clone: Path, *args: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-C",
            str(clone),
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "user.name=t",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    return done.stdout.strip()


def _commit(clone: Path, subject: str) -> str:
    _git(clone, "commit", "--allow-empty", "-q", "-m", subject)
    return _git(clone, "rev-parse", "HEAD")


def _clone(home: Path, name: str) -> Path:
    clone = home / name
    clone.mkdir(parents=True)
    _git(clone, "init", "-q")
    _commit(clone, "base")
    return clone


def _environment(tmp_path: Path, home: Path, image_tag: str) -> dict[str, str]:
    """Settings with no runtime host: only the fake read-only kubectl answers for the runtime."""
    pods = {
        "items": [
            {
                "metadata": {
                    "name": "omninode-runtime-abc-1",
                    "ownerReferences": [{"name": "omninode-runtime-abc"}],
                },
                "status": {"startTime": "2026-01-02T03:00:00+00:00"},
                "spec": {
                    "containers": [{"image": f"registry:5000/lab/runtime:{image_tag}"}]
                },
            }
        ]
    }
    (tmp_path / "pods.json").write_text(json.dumps(pods), encoding="utf-8")
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/bin/sh\n"
        f'[ "$3" = get ] && exec cat {tmp_path / "pods.json"}\n'
        "echo '2026-01-02 03:00:01 [INFO] boot'\n",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)

    dev_deploy = yaml.safe_load(
        (
            _PACKAGE / "node_dev_deploy_reading_effect" / "overlay.example.yaml"
        ).read_text(encoding="utf-8")
    )
    dev_deploy["deploy_agent"]["kubectl_command"] = [str(kubectl)]
    documents = {
        "node_dev_deploy_reading_effect": dev_deploy,
        "merged_change_runners": {"runners": []},
        "runtime_host_reads": {
            "ssh_host_env": "UNSET_RUNTIME_SSH_HOST",
            "compose_project": "p",
            "fleet_service": "s",
            "provenance_service": "s",
            "provenance_path": "/app/build-provenance.json",
            "repo_refs": [
                {
                    "repo": "omnibase_infra",
                    "clone_relpath": "omnibase_infra",
                    "ref_path": ["infra_vcs_ref"],
                },
                {
                    "repo": "omnimarket",
                    "clone_relpath": "omnimarket",
                    "ref_path": ["per_repo_vcs_provenance", "omnimarket", "vcs_ref"],
                },
            ],
            "timeout_seconds": 30,
        },
    }
    for overlay_id, document in documents.items():
        target = tmp_path / "settings" / overlay_id
        target.mkdir(parents=True)
        (target / "overlay.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    return {
        "OMNI_HOME": str(home),
        "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "settings"),
        "PATH": "/usr/bin:/bin",
    }


def test_the_image_tag_commit_answers_in_build_for_the_repository_that_holds_it(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    market = _clone(home, "omnimarket")
    _clone(home, "omnibase_infra")
    included = _commit(market, "included (#1)")
    built = _commit(market, "the build")
    later = _commit(market, "later (#2)")
    env = _environment(tmp_path, home, f"20260102T023000Z-{built[:8]}")
    changes = (
        ModelMcrChange(repo="omnimarket", number=1, merge_sha=included),
        ModelMcrChange(repo="omnimarket", number=2, merge_sha=later),
        ModelMcrChange(repo="omnibase_infra", number=3, merge_sha="a" * 40),
    )

    facts, unread, started = build_sources(env, _NOW).read_build(changes)

    assert {(f.repo, f.number): f.in_build for f in facts} == {
        ("omnimarket", 1): True,
        ("omnimarket", 2): False,
    }
    # The tag names no infra commit, so infra is unread and never "not in the build".
    assert unread == ("omnibase_infra",)
    assert started == datetime(2026, 1, 2, 3, 0, tzinfo=UTC)


def test_a_tag_commit_no_clone_holds_reads_every_recorded_repository_unread(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    market = _clone(home, "omnimarket")
    _clone(home, "omnibase_infra")
    sha = _commit(market, "merged (#1)")
    env = _environment(tmp_path, home, "20260102T023000Z-0badc0de")
    changes = (ModelMcrChange(repo="omnimarket", number=1, merge_sha=sha),)

    facts, unread, _ = build_sources(env, _NOW).read_build(changes)

    assert facts == ()
    assert "omnimarket" in unread
