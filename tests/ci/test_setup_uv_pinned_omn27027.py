# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27027: every setup-uv step pins uv through one UV_VERSION env.

A setup-uv step with version ``latest`` (or no version) resolves uv through the
GitHub API on every job. Each lane's base merge reruns about 163 checks, which
exhausted the installation rate limit. The rule: each step names
``${{ env.UV_VERSION }}`` (or a literal x.y.z), and the workflow's top-level
``env`` carries ``UV_VERSION`` as a literal x.y.z.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
GITHUB = REPO_ROOT / ".github"
_SEMVER = re.compile(r"\d+\.\d+\.\d+")
_ENV_REF = "${{ env.UV_VERSION }}"


def _steps(doc: dict[str, Any]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for job in (doc.get("jobs") or {}).values():
        if isinstance(job, dict):
            steps.extend(s for s in job.get("steps") or [] if isinstance(s, dict))
    runs = doc.get("runs")
    if isinstance(runs, dict):
        steps.extend(s for s in runs.get("steps") or [] if isinstance(s, dict))
    return steps


def setup_uv_violations(doc: dict[str, Any]) -> list[str]:
    """Return one message per setup-uv step that does not pin uv."""
    problems: list[str] = []
    env = doc.get("env") if isinstance(doc.get("env"), dict) else {}
    env_pin = str(env.get("UV_VERSION", ""))
    for step in _steps(doc):
        if "astral-sh/setup-uv" not in str(step.get("uses", "")):
            continue
        name = step.get("name", step.get("uses"))
        version = str((step.get("with") or {}).get("version", "")).strip()
        if version == _ENV_REF:
            if not _SEMVER.fullmatch(env_pin):
                problems.append(f"{name}: env.UV_VERSION is not a pinned x.y.z")
        elif not _SEMVER.fullmatch(version):
            problems.append(f"{name}: version {version or '<none>'!r} is not pinned")
    return problems


def _workflow_files() -> list[Path]:
    return sorted([*GITHUB.rglob("*.yml"), *GITHUB.rglob("*.yaml")])


def test_setup_uv_pinned_in_every_workflow() -> None:
    offenders: list[str] = []
    for path in _workflow_files():
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            offenders.extend(
                f"{path.relative_to(REPO_ROOT)}: {p}" for p in setup_uv_violations(doc)
            )
    assert not offenders, "setup-uv not pinned:\n" + "\n".join(offenders)


def _doc(version: str | None, env: str | None = "0.8.3") -> dict[str, Any]:
    step: dict[str, Any] = {"uses": "astral-sh/setup-uv@abc"}
    if version is not None:
        step["with"] = {"version": version}
    doc: dict[str, Any] = {"jobs": {"j": {"steps": [step]}}}
    if env is not None:
        doc["env"] = {"UV_VERSION": env}
    return doc


@pytest.mark.parametrize("version", ["latest", None, "", "0.8", "0.x"])
def test_setup_uv_pinned_refuses_latest_or_missing(version: str | None) -> None:
    assert setup_uv_violations(_doc(version))


def test_setup_uv_pinned_accepts_env_pin_and_literal() -> None:
    assert not setup_uv_violations(_doc(_ENV_REF))
    assert not setup_uv_violations(_doc("0.8.3", env=None))


def test_setup_uv_pinned_refuses_env_ref_without_env_pin() -> None:
    assert setup_uv_violations(_doc(_ENV_REF, env=None))
    assert setup_uv_violations(_doc(_ENV_REF, env="latest"))
