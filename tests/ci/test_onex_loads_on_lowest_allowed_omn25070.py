# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every onex command loads on the lowest omnibase-core and omnibase-infra omnimarket allows.

Incident: omnimarket#9100 (merged 2026-12-26) imported a module that omnibase-infra has since
0.38.112, and omnimarket#9290 (merged 2026-12-27) read a value that omnibase-core has since
0.47.100, while pyproject.toml still allowed 0.38.105 and 0.47.91. Both releases were on PyPI
by then, and the pull request checks install the newest release or the versions uv.lock names,
so all were green. An onex built on the older versions omninode-onex pins could not load
``onex tui`` and, after #9290, ``onex cloud``, ``local``, ``dashboard`` and ``metering``.

Failure mode it catches: an onex command needs, when it is loaded, something a sibling release
added, and the declared floor stays below that release. It does not see an import inside a
function that runs later. The Installed Wheel Imports check, on the newest release PyPI has,
also refuses a module, name or attribute that is missing when a module is imported.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    COMMAND_LOAD_PROBE,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SIBLINGS = ("omnibase-core", "omnibase-infra")
#: The commands of the incident. All come from omnimarket's own entry points.
OMNIMARKET_COMMANDS = {"cloud", "dashboard", "local", "metering", "tui"}

_WHAT_IS_TESTED = """import json
import click
import omnibase_core, omnibase_infra
from omnibase_core.cli.cli_commands import cli

names = cli.list_commands(click.Context(cli, info_name="onex"))
files = [omnibase_core.__file__, omnibase_infra.__file__]
print(json.dumps({"files": files, "commands": names}))
"""

_WHAT_TO_DO = """
What to do: raise the floor of the named package to the first release that carries what is
missing, in BOTH places of pyproject.toml ([project] dependencies and [tool.uv]
override-dependencies). Then raise its pin in packages/omninode-onex/pyproject.toml and in
tests/ci/test_omninode_onex_package_omn25070.py. If no release on PyPI carries it yet, that
release has to come first.
"""


def _lowest_allowed() -> list[str]:
    """``name==floor`` for each sibling, from this repository's declared ranges."""
    with (REPO_ROOT / "pyproject.toml").open("rb") as stream:
        declared = tomllib.load(stream)["project"]["dependencies"]
    ranges = {r.name: r.specifier for r in map(Requirement, declared)}
    lowest = []
    for name in SIBLINGS:
        (floor,) = [s.version for s in ranges[name] if s.operator == ">="]
        lowest.append(f"{name}=={floor}")
    return lowest


@pytest.mark.integration
def test_every_onex_command_loads_on_the_lowest_allowed_siblings(
    tmp_path: Path,
) -> None:
    """The check ``onex update`` runs on a new onex, with the floors ahead on the path."""
    uv = shutil.which("uv")
    assert uv is not None, "uv is not on PATH"
    lowest = _lowest_allowed()
    floors = tmp_path / "floors"
    # --no-config and an empty folder: this repository's [tool.uv] would put its own
    # git tags in the place of the releases asked for.
    installed = subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--no-config",
            "--no-deps",
            "--only-binary",
            ":all:",
            "--python",
            sys.executable,
            "--target",
            str(floors),
            *lowest,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert installed.returncode == 0, installed.stderr

    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(floors)}

    def run(code: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-P", "-c", code],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )

    # Without these two the check could pass on the newer versions this checkout installs,
    # or on a list that holds none of omnimarket's commands.
    tested = run(_WHAT_IS_TESTED)
    assert tested.returncode == 0, tested.stderr
    seen = json.loads(tested.stdout.splitlines()[-1])
    assert all(file.startswith(str(floors)) for file in seen["files"]), seen["files"]
    assert set(seen["commands"]) >= OMNIMARKET_COMMANDS, seen["commands"]

    loaded = run(COMMAND_LOAD_PROBE)
    log = home / ".onex" / "logs" / "onex.log"
    cause = log.read_text(encoding="utf-8")[-1500:] if log.is_file() else ""
    assert loaded.returncode == 0, (
        f"on {', '.join(lowest)}: {loaded.stderr.strip()}\n{cause}\n{_WHAT_TO_DO}"
    )
