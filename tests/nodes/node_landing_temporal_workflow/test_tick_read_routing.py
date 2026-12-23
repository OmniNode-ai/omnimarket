# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The controller tick's GitHub read routing (OMN-28211).

When the node's contract turns it on, the tick's ``PATH`` starts with the read-routing shim's directory and the two
routing variables are set; the shim itself keeps writes and admin-only reads on the login. Off, or with no shim or no
token command on the host, the tick's environment is what the installer declared.
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_landing_temporal_workflow.runtime_landing_temporal import (
    cmd_controller_tick,
    contract_config,
)

pytestmark = pytest.mark.unit

FAKE_CONTROLLER = """
import json, os, sys
from pathlib import Path
names = ("PATH", "ONEX_GH_READ_ROUTING", "GH_READ_TOKEN_CMD")
Path(os.environ["FAKE_SEEN"]).write_text(json.dumps({n: os.environ.get(n) for n in names}), encoding="utf-8")
"""

FAKE_BEFORE = """
import os
from pathlib import Path
Path(os.environ["FAKE_BEFORE_SEEN"]).write_text(os.environ["PATH"], encoding="utf-8")
"""

BASE_PATH = os.pathsep.join(["/usr/bin", "/bin"])


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    routing: dict[str, Any] | None,
    tick_env: dict[str, str] | None = None,
    install_shim: bool = True,
) -> dict[str, Any]:
    """One controller tick through the step's own command, answering what the fake controller saw."""
    shim_dir = tmp_path / "home" / "lane-bin"
    shim_dir.mkdir(parents=True)
    if install_shim:
        shim = shim_dir / "gh"
        shim.write_text("#!/bin/sh\n", encoding="utf-8")
        shim.chmod(0o755)
    controller = tmp_path / "landing_controller.py"
    controller.write_text(FAKE_CONTROLLER, encoding="utf-8")
    before = tmp_path / "before.py"
    before.write_text(FAKE_BEFORE, encoding="utf-8")
    command = {
        "argv": [sys.executable, str(controller)],
        "env": {
            "PATH": BASE_PATH,
            "HOME": str(tmp_path / "home"),
            "FAKE_SEEN": str(tmp_path / "seen.json"),
            "FAKE_BEFORE_SEEN": str(tmp_path / "before.txt"),
            **(tick_env or {}),
        },
        "cwd": str(tmp_path),
        "state_dir": str(tmp_path / "state"),
        "before": [[sys.executable, str(before)]],
    }
    path = tmp_path / "tick_command.json"
    path.write_text(json.dumps(command), encoding="utf-8")
    cfg = contract_config()
    if routing is not None:
        cfg["controller_tick"]["read_routing"] = routing
    step = {"step": "decide", "step_key": "k", "workflow_id": "p", "run_id": "r"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(step)))
    environ = {
        "ONEX_LANDING_CONTROLLER_TICK_COMMAND": str(path),
        "ONEX_LANDING_PASS_STEP_STATE_DIR": str(tmp_path / "steps"),
    }
    assert cmd_controller_tick(cfg, environ) == 0
    seen: dict[str, Any] = json.loads((tmp_path / "seen.json").read_text("utf-8"))
    seen["before_path"] = (tmp_path / "before.txt").read_text("utf-8")
    seen["shim_dir"] = str(shim_dir)
    return seen


ON = {"enabled": True, "shim_directory": "lane-bin"}
TOKEN = {"GH_READ_TOKEN_CMD": "reader-token-command"}


def test_contract_on_puts_the_shim_first_and_sets_both_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run(tmp_path, monkeypatch, routing=ON, tick_env=TOKEN)

    assert seen["PATH"] == os.pathsep.join([seen["shim_dir"], BASE_PATH])
    assert seen["ONEX_GH_READ_ROUTING"] == "1"
    assert seen["GH_READ_TOKEN_CMD"] == "reader-token-command"
    # the steps before the tick (the watcher mirror copy) are not GitHub readers and stay as installed
    assert seen["before_path"] == BASE_PATH


def test_the_token_command_can_come_from_the_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run(
        tmp_path, monkeypatch, routing={**ON, "token_command": "declared-command"}
    )

    assert seen["GH_READ_TOKEN_CMD"] == "declared-command"
    assert seen["ONEX_GH_READ_ROUTING"] == "1"


def test_the_shipped_contract_leaves_routing_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run(tmp_path, monkeypatch, routing=None, tick_env=TOKEN)

    assert seen["PATH"] == BASE_PATH
    assert seen["ONEX_GH_READ_ROUTING"] is None


@pytest.mark.parametrize(
    ("tick_env", "install_shim"),
    [
        ({}, True),
        (TOKEN, False),
        ({**TOKEN, "ONEX_GH_READ_ROUTING": "0"}, True),
    ],
    ids=["no-token-command", "no-shim-on-host", "host-turns-it-off"],
)
def test_contract_on_stays_off_when_the_host_cannot_or_will_not_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tick_env: dict[str, str],
    install_shim: bool,
) -> None:
    seen = _run(
        tmp_path,
        monkeypatch,
        routing=ON,
        tick_env=tick_env,
        install_shim=install_shim,
    )

    assert seen["PATH"] == BASE_PATH
    assert seen["ONEX_GH_READ_ROUTING"] == tick_env.get("ONEX_GH_READ_ROUTING")
