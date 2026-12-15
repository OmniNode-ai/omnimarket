# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""omnimarket runs omnibase_core's handler-di-gate, and the gate refuses a self-built handler.

The tests read the hook's own pin and arguments from ``.pre-commit-config.yaml`` and run the
core runtime at that pin on a fixture module, the way the hook does. Before the wiring there is
no such hook block, so every test here fails; the pinned core carries the call-site rule.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE_ARGS = ["--baseline", ".onex_ratchets/handler_di_baseline.txt"]
RUNTIME = "omnibase_core.nodes.node_handler_di_check_effect.runtime_handler_di_check"

SELF_BUILT = """\
from omnibase_core.handlers.handler_delegation import HandlerDelegation


class Poller:
    def __init__(self) -> None:
        self._handler = HandlerDelegation()

    def poll(self) -> None:
        self._handler.handle(None)
"""

INJECTED = """\
from omnibase_core.handlers.handler_delegation import HandlerDelegation


class Poller:
    def __init__(self, handler: HandlerDelegation) -> None:
        self._handler = handler

    def poll(self) -> None:
        self._handler.handle(None)
"""


def _gate_hook() -> tuple[str, dict[str, Any]]:
    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text())
    for repo in config["repos"]:
        if str(repo.get("repo", "")).endswith("/omnibase_core"):
            for hook in repo["hooks"]:
                if hook["id"] == "handler-di-gate":
                    return str(repo["rev"]), hook
    pytest.fail("handler-di-gate is not wired in .pre-commit-config.yaml")


def _run_gate(tmp_path: Path, source: str) -> subprocess.CompletedProcess[str]:
    rev, _ = _gate_hook()
    module = tmp_path / "poller.py"
    module.write_text(source)
    empty_baseline = tmp_path / "baseline.txt"
    empty_baseline.write_text("")
    return subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--with",
            f"omnibase-core @ git+https://github.com/OmniNode-ai/omnibase_core@{rev}",
            "python",
            "-m",
            RUNTIME,
            "--repo-root",
            str(tmp_path),
            "--baseline",
            str(empty_baseline),
            str(module),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=540,
    )


def test_handler_di_gate_is_wired_with_the_shrink_only_baseline() -> None:
    _, hook = _gate_hook()
    assert hook.get("args") == BASELINE_ARGS
    assert (REPO_ROOT / ".onex_ratchets" / "handler_di_baseline.txt").is_file()
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert RUNTIME in ci, "ci.yml does not run the handler DI check"


def test_handler_di_refuses_self_built(tmp_path: Path) -> None:
    result = _run_gate(tmp_path, SELF_BUILT)
    assert result.returncode == 1, result.stderr
    assert "call_site_construction" in result.stderr, result.stderr


def test_handler_di_accepts_injected(tmp_path: Path) -> None:
    result = _run_gate(tmp_path, INJECTED)
    assert result.returncode == 0, result.stderr
