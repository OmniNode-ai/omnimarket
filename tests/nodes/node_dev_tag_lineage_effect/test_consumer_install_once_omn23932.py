# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The dev-tag consumer command line cases install the checkout once per process.

The live module is run in a child pytest process with ``subprocess.run`` replaced,
so no package is installed and no network is used. The child's cases are not
judged here; only the commands they start are counted.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[3]
_LIVE = Path(__file__).resolve().parent / "live" / "test_dev_tag_lineage_live.py"
_NODE_MODULE = "omnimarket.nodes.node_dev_tag_lineage_effect.runtime_dev_tag_lineage"
_RECORDER = """\
import json
import os
import subprocess


def pytest_runtestloop(session):
    def record(argv, **kwargs):
        with open(os.environ["RECORDED_COMMANDS"], "a") as log:
            log.write(json.dumps([str(part) for part in argv]) + "\\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    subprocess.run = record
"""


def _installs(argv: list[str]) -> bool:
    """Whether a command installs the checkout: ``uv pip install`` or ``uv run --with``."""
    return argv[:3] == ["uv", "pip", "install"] or (
        argv[:2] == ["uv", "run"] and "--with" in argv
    )


def test_consumer_command_line_cases_install_once(tmp_path: Path) -> None:
    (tmp_path / "record_commands.py").write_text(_RECORDER)
    log = tmp_path / "commands.jsonl"
    env = dict(os.environ)
    env.pop("PYTEST_ADDOPTS", None)
    env["ONEX_DEV_TAG_LINEAGE_LIVE"] = "1"
    env["RECORDED_COMMANDS"] = str(log)
    env["PYTHONPATH"] = os.pathsep.join(
        entry for entry in (str(tmp_path), env.get("PYTHONPATH")) if entry
    )

    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(_LIVE),
            "-k",
            "test_cli_from_external_directory",
            "-p",
            "record_commands",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            "-n",
            "0",
            "--no-cov",
            "-q",
        ],
        cwd=_REPO,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert log.exists(), child.stdout + child.stderr
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    cases = [argv for argv in commands if _NODE_MODULE in argv]
    assert len(cases) == 7, child.stdout + child.stderr
    assert len([argv for argv in commands if _installs(argv)]) == 1
