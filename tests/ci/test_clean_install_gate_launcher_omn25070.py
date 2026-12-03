"""The clean-install gate gets ``onex`` from a distribution in this repository.

The gate installs the newest ``omnibase-core`` from the package index. Core
0.47.85 stopped declaring ``onex``, and the gate then had no launcher to probe.
"""

from __future__ import annotations

import shlex
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _customer_venv_installs() -> list[list[str]]:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    commands: list[list[str]] = []
    for step in workflow["jobs"]["customer-clean-install"]["steps"]:
        script = str(step.get("run", "")).replace("\\\n", " ")
        for line in script.splitlines():
            words = shlex.split(line, comments=True)
            if words[:3] == ["uv", "pip", "install"]:
                commands.append(words[3:])
    return commands


def _declares_onex(argument: str) -> bool:
    pyproject = REPO_ROOT / argument / "pyproject.toml"
    if not argument.startswith("./") or not pyproject.is_file():
        return False
    project = tomllib.loads(pyproject.read_text())["project"]
    return "onex" in project.get("scripts", {})


@pytest.mark.unit
def test_the_gate_installs_this_repositorys_onex_launcher_beside_the_head() -> None:
    commands = _customer_venv_installs()
    launcher = [c for c in commands if any(_declares_onex(a) for a in c)]

    assert launcher, "no install into the customer venv provides `onex`"
    # With its own pins the launcher package would replace the head's wheel with
    # the released omnimarket, and the gate would stop testing this head.
    assert all("--no-deps" in c for c in launcher)
