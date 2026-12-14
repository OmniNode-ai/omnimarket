# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R2 scenario runs its onex commands the way a customer machine does: with no registry workspace bound (OMN-23172).

Recorded failure: from the slot 2026-12-07T11:00Z every hourly R2 run ended red on onboarded, local_added,
list_names_both, delegated_to_local_url and both_listed_in_order. ``onex models add`` now saves nothing when its own
test delegation fails (OMN-26620 AC52 and AC97). The scenario ran ``onex`` through the registry launcher, which exports
the registry workspace root; the add's test delegation then took that workspace's shared-bus transport and was refused
before dispatch in the scenario's fresh home (no lane identity), so no provider and no local model was saved. A customer
machine has no workspace bound and the same add answers in process and saves.

The child therefore runs the dispatch interpreter's CLI module directly, and its PATH holds no ``onex`` launcher, so the
add's inner test delegation resolves the module launcher too and stays unbound.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from omnimarket.nodes.node_delegation_scenario_r2_effect.handlers.handler_scenario_r2 import (
    HandlerSubprocessCommand,
)

pytestmark = pytest.mark.unit

CLI_MODULE = "omnibase_core.cli.cli_commands"


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _registry(tmp_path: Path) -> tuple[Path, Path]:
    """A registry root with a dispatch interpreter that echoes its argv, and a launcher directory holding ``onex``."""
    root = tmp_path / "registry"
    _executable(root / ".onex-dispatch-venv" / "bin" / "python", 'printf "%s\\n" "$@"')
    scripts = root / "omnibase_infra" / "scripts"
    _executable(scripts / "onex", "exit 99")
    return root, scripts


def _source(root: Path, scripts: Path, **extra: str) -> dict[str, str]:
    return {
        "OMNI_HOME": str(root),
        "PATH": f"{scripts}:/usr/bin:/bin",
        "OMNIBASE_PATH": str(root),
        **extra,
    }


def _run(
    tmp_path: Path, source: dict[str, str], argv: list[str]
) -> tuple[int, list[str]]:
    outcome = HandlerSubprocessCommand(source).run(
        argv, stdin=None, home=tmp_path / "home", timeout_seconds=30
    )
    return outcome.returncode, outcome.stdout.splitlines()


@pytest.fixture(autouse=True)
def _home(tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()


def test_onex_runs_as_the_dispatch_interpreters_cli_module(tmp_path: Path) -> None:
    root, scripts = _registry(tmp_path)
    code, lines = _run(
        tmp_path, _source(root, scripts), ["onex", "models", "list", "--json"]
    )
    assert code == 0
    assert lines == ["-m", CLI_MODULE, "models", "list", "--json"]


def test_the_child_path_holds_no_onex_launcher(tmp_path: Path) -> None:
    """The add's inner test delegation resolves ``onex`` from PATH; the registry launcher would bind the workspace again."""
    root, scripts = _registry(tmp_path)
    _, lines = _run(tmp_path, _source(root, scripts), ["/usr/bin/env"])
    path = next(line for line in lines if line.startswith("PATH="))
    entries = path.removeprefix("PATH=").split(":")
    assert str(scripts) not in entries
    assert "/usr/bin" in entries


def test_the_child_environment_binds_no_workspace(tmp_path: Path) -> None:
    root, scripts = _registry(tmp_path)
    _, lines = _run(tmp_path, _source(root, scripts), ["/usr/bin/env"])
    names = {line.partition("=")[0] for line in lines}
    assert "OMNIBASE_PATH" not in names
    assert "OMNI_HOME" not in names


def test_a_dispatch_venv_override_is_honoured(tmp_path: Path) -> None:
    root, scripts = _registry(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    _executable(elsewhere / "bin" / "python", 'printf "other:%s\\n" "$@"')
    code, lines = _run(
        tmp_path,
        _source(root, scripts, ONEX_DISPATCH_VENV=str(elsewhere)),
        ["onex", "models", "list"],
    )
    assert code == 0
    assert lines[0] == "other:-m"


def test_failing_control_without_a_dispatch_interpreter_the_command_and_path_stand(
    tmp_path: Path,
) -> None:
    root, scripts = _registry(tmp_path)
    os.remove(root / ".onex-dispatch-venv" / "bin" / "python")
    code, _ = _run(tmp_path, _source(root, scripts), ["onex", "models", "list"])
    assert code == 99  # the registry launcher ran: nothing was rewritten
    _, lines = _run(tmp_path, _source(root, scripts), ["/usr/bin/env"])
    path = next(line for line in lines if line.startswith("PATH="))
    assert str(scripts) in path.removeprefix("PATH=").split(":")


def test_failing_control_a_command_that_is_not_onex_is_left_alone(
    tmp_path: Path,
) -> None:
    root, scripts = _registry(tmp_path)
    code, lines = _run(tmp_path, _source(root, scripts), ["/bin/echo", "models"])
    assert code == 0
    assert lines == ["models"]
