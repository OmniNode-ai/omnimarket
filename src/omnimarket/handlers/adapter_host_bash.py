# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one way a node runs a bash script on a host: here, or over ssh. The caller reads the exit code."""

from __future__ import annotations

import subprocess
from importlib.resources import files

import yaml


def host_script_bound() -> float:
    """The seconds a host measurement may take: the host state node's declared ``timeout_ms``."""
    contract = files("omnimarket.nodes.node_host_state_effect") / "contract.yaml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return float(document["descriptor"]["timeout_ms"]) / 1000


def run_bash(
    ssh_target: str | None,
    script: str,
    *,
    timeout: float,
    connect_timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a script through ``bash -s``, here or on the ssh target. Exit 255 on a target: ssh itself did not connect."""
    if ssh_target is None:
        argv = ["bash", "-s"]
    else:
        limit = (
            []
            if connect_timeout is None
            else ["-o", f"ConnectTimeout={connect_timeout}"]
        )
        argv = ["ssh", "-o", "BatchMode=yes", *limit, ssh_target, "bash", "-s"]
    return subprocess.run(
        argv, input=script, text=True, capture_output=True, check=False, timeout=timeout
    )


__all__ = ["host_script_bound", "run_bash"]
