# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28096: the market runtime image names the omnimarket commit it installs.

The layer replaces omnimarket but used to leave /app/build-provenance.json as the infra
base wrote it, so a release-mode base left an image naming no commit and a workspace base
left it naming the base's staged commit. These tests run the step of
``Dockerfile.runtime`` that writes the record, against a manifest in a temporary
directory, and prove the record is written and that the build stops without a commit.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
RUN_OPEN = "RUN /app/.venv/bin/python - <<'PROVENANCE'"
RUN_CLOSE = "PROVENANCE"
MANIFEST_LITERAL = 'Path("/app/build-provenance.json")'
SHA = "a" * 40
OTHER_SHA = "b" * 40


def dockerfile_lines() -> list[str]:
    return (ROOT / "Dockerfile.runtime").read_text(encoding="utf-8").splitlines()


def provenance_script() -> str:
    lines = dockerfile_lines()
    assert lines.count(RUN_OPEN) == 1, "no step writes the omnimarket commit"
    start = lines.index(RUN_OPEN) + 1
    end = lines.index(RUN_CLOSE, start)
    return "\n".join(lines[start:end]) + "\n"


def release_manifest() -> dict[str, Any]:
    """What a release-mode infra base writes: no sibling at all."""
    return {"build_source": "release", "per_repo_vcs_provenance": {"siblings": {}}}


def staged_manifest(ref: str) -> dict[str, Any]:
    """What a workspace-mode infra base writes for its staged omnimarket tree."""
    record = {"vcs_ref": ref, "vcs_dirty": False, "vcs_branch": "dev"}
    return {
        "build_source": "workspace",
        "per_repo_vcs_provenance": {"siblings": {"omnimarket": record}},
    }


def run_step(
    tmp_path: Path, manifest: dict[str, Any] | None, build_args: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
    path = tmp_path / "build-provenance.json"
    if manifest is not None:
        path.write_text(json.dumps(manifest), encoding="utf-8")
    script = provenance_script()
    assert script.count(MANIFEST_LITERAL) == 1
    script = script.replace(MANIFEST_LITERAL, f"Path({str(path)!r})")
    env = {k: v for k, v in os.environ.items() if not k.startswith("OMNIMARKET_")}
    done = subprocess.run(
        [sys.executable, "-"],
        input=script,
        capture_output=True,
        text=True,
        env={**env, **build_args},
        check=False,
    )
    after = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    return done, after


def recorded(manifest: dict[str, Any] | None) -> dict[str, Any]:
    assert manifest is not None
    record: dict[str, Any] = manifest["per_repo_vcs_provenance"]["siblings"][
        "omnimarket"
    ]
    return record


@pytest.mark.unit
@pytest.mark.parametrize("base", [release_manifest(), staged_manifest(OTHER_SHA)])
def test_omnimarket_commit_is_recorded_over_any_base(
    tmp_path: Path, base: dict[str, Any]
) -> None:
    done, after = run_step(
        tmp_path,
        base,
        {"OMNIMARKET_VCS_REF": SHA, "OMNIMARKET_SOURCE_DIRTY": "false"},
    )
    assert done.returncode == 0, done.stderr
    assert recorded(after) == {
        "vcs_ref": SHA,
        "vcs_dirty": False,
        "vcs_branch": "HEAD",
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "build_args",
    [
        {},
        {"OMNIMARKET_VCS_REF": "unknown"},
        {"OMNIMARKET_VCS_REF": "dev"},
        {"OMNIMARKET_VCS_REF": SHA[:12]},
        {"OMNIMARKET_REF": "origin/dev"},
        {"OMNIMARKET_REF": SHA},
        {"OMNIMARKET_VCS_REF": SHA, "OMNIMARKET_SOURCE_DIRTY": "no"},
    ],
)
def test_omnimarket_commit_build_fails_without_it(
    tmp_path: Path, build_args: dict[str, str]
) -> None:
    done, after = run_step(tmp_path, staged_manifest(OTHER_SHA), build_args)
    assert done.returncode != 0
    assert "OMN-28096" in done.stderr
    assert recorded(after)["vcs_ref"] == OTHER_SHA


@pytest.mark.unit
def test_omnimarket_commit_build_fails_without_a_base_manifest(tmp_path: Path) -> None:
    done, after = run_step(tmp_path, None, {"OMNIMARKET_VCS_REF": SHA})
    assert done.returncode != 0
    assert "OMN-28096" in done.stderr
    assert after is None


@pytest.mark.unit
@pytest.mark.parametrize("name", ["OMNIMARKET_VCS_REF", "OMNIMARKET_REF"])
def test_omnimarket_commit_keeps_the_staged_record_of_the_same_commit(
    tmp_path: Path, name: str
) -> None:
    done, after = run_step(tmp_path, staged_manifest(SHA), {name: SHA})
    assert done.returncode == 0, done.stderr
    assert recorded(after) == {"vcs_ref": SHA, "vcs_dirty": False, "vcs_branch": "dev"}


@pytest.mark.unit
def test_omnimarket_commit_undeclared_tree_is_recorded_dirty(tmp_path: Path) -> None:
    done, after = run_step(tmp_path, release_manifest(), {"OMNIMARKET_VCS_REF": SHA})
    assert done.returncode == 0, done.stderr
    assert recorded(after)["vcs_dirty"] is True


@pytest.mark.unit
def test_omnimarket_commit_label_names_the_same_commit() -> None:
    assert (
        "LABEL com.omninode.omnimarket_vcs_ref=${OMNIMARKET_VCS_REF:-${OMNIMARKET_REF}}"
        in dockerfile_lines()
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "workflow", ["build-and-push-omnimarket-runtime.yml", "runtime-boot-composed.yml"]
)
def test_omnimarket_commit_workflows_read_it_back_from_the_image(workflow: str) -> None:
    text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    assert "OMNIMARKET_SOURCE_DIRTY=false" in text
    assert "['per_repo_vcs_provenance']['siblings']['omnimarket']" in text
