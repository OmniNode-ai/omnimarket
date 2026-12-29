# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The dev-tag consumer command line cases all get the caller's uv cache.

The live module is run in a child pytest process with ``subprocess.run`` replaced,
so no package is installed and no network is used. The child's cases are not
judged here; only the uv cache each command would use is read.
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
        env = kwargs["env"]
        home = env.get("XDG_CACHE_HOME") or os.path.join(env["HOME"], ".cache")
        cache = env.get("UV_CACHE_DIR") or os.path.join(home, "uv")
        with open(os.environ["RECORDED_COMMANDS"], "a") as log:
            log.write(json.dumps([[str(part) for part in argv], cache]) + "\\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    subprocess.run = record
"""


@pytest.mark.parametrize(
    ("caller_variable", "expected"),
    [("XDG_CACHE_HOME", "caller/uv"), ("UV_CACHE_DIR", "caller")],
)
def test_every_consumer_case_gets_the_callers_uv_cache(
    tmp_path: Path, caller_variable: str, expected: str
) -> None:
    (tmp_path / "record_commands.py").write_text(_RECORDER)
    log = tmp_path / "commands.jsonl"
    env = dict(os.environ)
    for name in ("PYTEST_ADDOPTS", "UV_CACHE_DIR", "XDG_CACHE_HOME"):
        env.pop(name, None)
    env[caller_variable] = str(tmp_path / "caller")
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
    caches = [
        cache
        for argv, cache in map(json.loads, log.read_text().splitlines())
        if _NODE_MODULE in argv
    ]
    assert caches == [str(tmp_path / expected)] * 7, child.stdout + child.stderr
