"""The CI gates that probe ``onex`` get it from a distribution in this repository.

The clean-install gate installs the newest ``omnibase-core`` from the package
index, and the sibling release gate installs the core uv.lock pins. Core 0.47.85
stopped declaring ``onex``, which leaves a gate on it with no launcher to probe.
"""

from __future__ import annotations

import shlex
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _uv_pip_installs(job: str) -> list[list[str]]:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    commands: list[list[str]] = []
    for step in workflow["jobs"][job]["steps"]:
        script = str(step.get("run", "")).replace("\\\n", " ")
        for line in script.splitlines():
            words = shlex.split(line, comments=True)
            if words[:3] == ["uv", "pip", "install"]:
                commands.append(words[3:])
    return commands


def _declares_onex(argument: str) -> bool:
    local = argument.replace("$GITHUB_WORKSPACE/", "./", 1)
    pyproject = REPO_ROOT / local / "pyproject.toml"
    if not local.startswith("./") or not pyproject.is_file():
        return False
    project = tomllib.loads(pyproject.read_text())["project"]
    return "onex" in project.get("scripts", {})


@pytest.mark.unit
@pytest.mark.parametrize(
    ("job", "venv"),
    [
        ("customer-clean-install", "customer-venv"),
        ("sibling-release-compat", "pinned-venv"),
    ],
)
def test_the_gate_installs_this_repositorys_onex_launcher_beside_the_head(
    job: str, venv: str
) -> None:
    commands = _uv_pip_installs(job)
    launcher = [c for c in commands if any(_declares_onex(a) for a in c)]

    assert launcher, f"no install into {venv} provides `onex`"
    assert all(f"$RUNNER_TEMP/{venv}/bin/python" in c for c in launcher)
    # With its own pins the launcher package would replace the head's wheel with
    # the released omnimarket, and the gate would stop testing this head.
    assert all("--no-deps" in c for c in launcher)
