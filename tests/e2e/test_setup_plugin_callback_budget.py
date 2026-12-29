# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A plugin's lifecycle budget times its callback, not the worker's own start.

Failures caught: a slow start of the lifecycle worker (a loaded host) read as a
timed-out callback, so a correct enable or disable is refused.
"""

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e


def test_a_slow_worker_start_does_not_spend_the_callback_budget(
    tmp_path: Path,
) -> None:
    package = tmp_path / "packages"
    metadata = package / "slow_start_plugin-1.0.0.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: slow-start-plugin\nVersion: 1.0.0\n"
    )
    (metadata / "entry_points.txt").write_text(
        "[onex.setup]\nslow = slow_start_plugin:PLUGIN\n"
    )
    # The import takes longer than the whole callback budget, in every process.
    (package / "slow_start_plugin.py").write_text(
        """
import time
from pathlib import Path
time.sleep(2)
PLUGIN = {"id":"slow-start","api_version":1,"version":"1.0.0","enabled_by_default":False,"components":["slow-start"],"lifecycle":{"enable":"slow_start_plugin:enable","timeout_seconds":1},"steps":[{"name":"slow-start","factory":"slow_start_plugin:Effect"}]}
def enable(onex_home):
    (Path(onex_home) / "enabled-by-callback").touch()
class Effect: pass
"""
    )
    home = tmp_path / "home"
    home.mkdir()

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_onex_setup_effect.cli_plugins",
            "enable",
            "slow-start",
            "--json",
        ],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(package)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (home / ".onex" / "enabled-by-callback").exists()
