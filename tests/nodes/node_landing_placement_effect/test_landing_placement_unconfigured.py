# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pool configuration refuses early; the explicit empty pool remains local-only."""

import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("override", "expected"), [(None, 75), ("[]", 0)])
def test_landing_placement_unconfigured(tmp_path, override, expected):
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("ONEX_LAB_RUN_HOSTS", "LANDING_POOL_HOSTS", "ONEX_REGISTRY_ROOT")
    }
    env["ONEX_SKILL_OVERLAY_ROOTS"] = str(tmp_path / "empty")
    if override is not None:
        env["LANDING_POOL_HOSTS"] = override
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_landing_placement_effect",
            "--pool",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == expected, done.stderr
    if expected:
        assert "lab_hosts.hosts" in done.stderr
    else:
        assert done.stdout.strip() == "[]"
